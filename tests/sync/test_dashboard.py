"""The Dashboard's view and its alerts (#2214 task 10.2)."""

import json
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.sync import scheduler, updates
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import alerts, catalog, history, queue
from parishkit.sync.jobs import dashboard as dash
from parishkit.sync.jobs.models import JobClock, JobCrashes, Run, Step
from parishkit.sync.logbook import health
from parishkit.sync.logbook.models import LogHealth
from parishkit.sync.modules.models import ConfigRevision, EntityName, ModuleState

from .planned_jobs import (
    CONTACTS,
    DOWNLOAD,
    GROUPS,
    NOW,
    REPORT,
    ROSTERS,
    install_chain,
    planted,
    setting,
    turn_on,
)
from .revisions import rewrite_revision
from .runs_states import REFUSED, ended, failed_download, run_of
from .test_runs_page import loop, page, words  # noqa: F401

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
REGIONS = ("dash-alerts", "dash-modules", "dash-running", "dash-recent")
WELL = "Nothing needs your attention."


@pytest.fixture
def dashboard(page):  # noqa: F811
    """The page's states and its regions' words."""

    def read(region="dash-alerts"):
        """What a region's own read shows."""
        return words(page.read(region, address="/"))

    page.shown = read
    return page


def standing():
    """Each alert's title and words, in the page's order."""
    return [(each.title, each.text) for each in alerts.standing(catalog.entries())]


def titles():
    """The alerts' titles."""
    return [title for title, _ in standing()]


def row(html, title):
    """One module's row."""
    found = re.findall(r'<tr role="row">\s*<th class.*?</tr>', html, re.DOTALL)
    (one,) = [words(each) for each in found if title in words(each.split("</th>")[0])]
    return one


def test_all_well(dashboard):
    """One quiet line, the modules, nothing running and the last runs."""
    dashboard.enter("well")
    assert dashboard.shown() == WELL
    html = dashboard.read("dash-modules", address="/")
    groups = row(html, "Google Groups")
    assert re.match(r"Google Groups On Succeeded .+ [AP]M ", groups)
    assert row(html, "ParishSoft download").endswith("When its data is needed")
    assert row(html, "Calendars") == "Calendars Off No run yet Not scheduled"
    nothing = "Nothing is running. No run is in line."
    assert dashboard.shown("dash-running") == nothing
    html = dashboard.read("dash-recent", address="/")
    assert html.count('id="runs-past-') == 3
    whole = dashboard.read(address="/")
    assert "5 modules · Sync " in words(whole)
    for region in REGIONS:
        assert f'id="{region}"' in whole


def test_nothing_is_installed(dashboard):
    """Each part says so."""
    dashboard.enter("nothing")
    assert dashboard.shown() == WELL
    assert "No modules are installed" in dashboard.shown("dash-modules")
    assert dashboard.shown("dash-recent") == "No run has ended yet."


def test_what_runs_now(dashboard):
    """Each step that does, with how far it is, and how many runs wait."""
    dashboard.enter("waiting")
    shown = dashboard.shown("dash-running")
    assert shown.startswith("Google Groups sync Comparing the members of 102 groups")
    assert "38 of 102 groups" in shown and "Running" in shown
    assert shown.endswith("1 run in line")
    # How its module did is still said, and by its own run alone.
    html = dashboard.read("dash-modules", address="/")
    assert row(html, "Google Groups").startswith("Google Groups On Succeeded")


def test_between_two_steps(dashboard):
    """The row is that of the step which the run goes on with."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    steps = [(DOWNLOAD, "succeeded", 4, {}), (GROUPS, "queued", None, {})]
    run = run_of(*steps, (ROSTERS, "queued", None, {}))
    shown = dashboard.shown("dash-running")
    assert shown == "Google Groups sync Starts next. Waiting No run is in line."
    run.steps.filter(position=2).update(state="running", started_at=timezone.now())
    shown = dashboard.shown("dash-running")
    assert shown == "Google Groups sync Running No run is in line."


def test_a_module_of_two_jobs(dashboard, monkeypatch):
    """The worst that either came to, not the latest, and the nearest time. A
    job that waits or runs is judged by its run before. One that is off isn't
    looked at, and no Preview is."""

    def shown():
        """Its row."""
        html = dashboard.read("dash-modules", address="/")
        return row(html, "Constant Contact")

    turn_on(DOWNLOAD, CONTACTS, REPORT)
    run_of((CONTACTS, "running", 0, {}), ago=9)
    assert shown().startswith("Constant Contact On Running since")
    Run.objects.all().delete()
    ended((REPORT, "failed", 4, {"reason": "No."}), ago=8)
    ended((CONTACTS, "succeeded", 4, {}), ago=7)
    assert shown().startswith("Constant Contact On Failed")
    run_of((REPORT, "queued", None, {}), started=False)
    assert shown().startswith("Constant Contact On Failed")
    Run.objects.filter(ended_at=None).delete()
    ended((REPORT, "succeeded", 4, {}), ago=6)
    preview = ended((REPORT, "failed", 4, {"preview": True}), ago=5)
    Run.objects.filter(pk=preview.pk).update(kind="preview")
    assert shown().startswith("Constant Contact On Succeeded")
    assert standing() == []
    ended((REPORT, "skipped", None, {"reason": "No."}), ago=4)
    assert shown().startswith("Constant Contact On Skipped")
    setting(REPORT, enabled=False)
    assert shown().startswith("Constant Contact On Succeeded")
    monkeypatch.setattr(dash.timezone, "now", lambda: NOW)
    for soon, later in ((CONTACTS, REPORT), (REPORT, CONTACTS)):
        setting(soon, enabled=True, schedule="daily 09:00")
        setting(later, enabled=True, schedule="daily 15:00")
        rows = {each["name"]: each for each in dash.modules(catalog.entries())}
        # Nine o'clock in New York.
        assert rows[CONTACTS.module]["next"].hour == 14


def test_when_the_next_run_is_without_a_time(dashboard, monkeypatch):
    """A paused download doesn't run as its data is needed."""

    def shown(title):
        """The last words of a module's row."""
        return row(dashboard.read("dash-modules", address="/"), title)

    turn_on(DOWNLOAD, GROUPS)
    assert shown("ParishSoft download").endswith("When its data is needed")
    paused = JobCrashes.objects.create(
        module=DOWNLOAD.module, job=DOWNLOAD.job, crashes=3, paused_at=timezone.now()
    )
    assert shown("ParishSoft download").endswith("Once it is turned back on")
    JobCrashes.objects.filter(pk=paused.pk).update(module=GROUPS.module)
    assert shown("Google Groups").endswith("Once it is turned back on")
    JobCrashes.objects.all().delete()
    monkeypatch.setattr(queue, "_reported_zone", None)
    CoreSettings.objects.update(timezone="Mars/Olympus")
    assert shown("Google Groups").endswith("Time zone not chosen")
    assert shown("ParishSoft download").endswith("When its data is needed")


def test_a_job_that_needs_one_that_is_off(dashboard):
    """Its module says so at once, in place of a time at which it would be
    skipped. What needs nothing keeps its time."""

    def shown(title):
        """A module's row."""
        return row(dashboard.read("dash-modules", address="/"), title)

    words_ = "ParishSoft download is off"
    turn_on(DOWNLOAD, GROUPS)
    assert words_ not in shown("Google Groups")
    setting(DOWNLOAD, enabled=False)
    assert shown("Google Groups") == f"Google Groups On No run yet {words_}"
    assert words_ not in shown("ParishSoft download")
    assert standing() == []
    # A job that is off waits for nothing.
    setting(GROUPS, enabled=False)
    assert words_ not in shown("Google Groups")
    setting(GROUPS, enabled=True)
    ModuleState.objects.filter(module=GROUPS.module).update(enabled=False)
    assert words_ not in shown("Google Groups")


def test_a_job_far_from_one_that_is_off(dashboard, settings):
    """It needs only the data of a job that needs it. Both pages say so."""
    download, _, _ = install_chain(settings, "FAR")
    words_ = "ParishSoft download is off"
    for address, region, count in (
        ("/", "dash-modules", 2),
        ("/runs/", "runs-jobs", 2),
    ):
        assert words_ not in dashboard.read(region, address=address)
        setting(download, enabled=False)
        shown = dashboard.read(region, address=address)
        assert shown.count(f"</svg>{words_}</span>") == count
        setting(download, enabled=True)


def test_a_read_makes_only_its_own_region(dashboard, monkeypatch):
    """Each reads again every few seconds."""
    dashboard.enter("well")
    made = []

    def noted(name, makes):
        """One of the page's parts, that says that it is made."""

        def make(*values):
            """Make it."""
            made.append(name)
            return makes(*values)

        return make

    parts = [
        (alerts, "standing", "dash-alerts"),
        (dash, "modules", "dash-modules"),
        (dash, "running", "dash-running"),
        (history, "latest", "dash-recent"),
    ]
    for where, name, region in parts:
        monkeypatch.setattr(where, name, noted(region, getattr(where, name)))
    for region in REGIONS:
        made.clear()
        dashboard.read(region, address="/")
        assert made == [region]


def test_a_failed_download_is_one_alert(dashboard):
    """Not one for each job that was skipped for it. It leads to its run."""
    run = dashboard.enter("failed")
    assert standing() == [("ParishSoft download failed", REFUSED)]
    html = dashboard.read("dash-alerts", address="/")
    assert f'href="/runs/{run.pk}/">Open run</a>' in html and "notice-danger" in html
    ended((DOWNLOAD, "succeeded", 4, {}))
    assert dashboard.shown() == WELL


@pytest.mark.parametrize(
    "state, words",
    [("failed", "failed"), ("timed_out", "timed out"), ("stalled", "stalled")],
)
def test_a_job_that_went_badly_the_last_time(loop, state, words):  # noqa: F811
    """A run after it that was cancelled, skipped or interrupted, or a
    Preview, changes nothing. A job turned off has none."""
    turn_on(GROUPS)
    bad = (f"Google Groups sync {words}", "No answer.")
    ended((GROUPS, state, 4, {"reason": "No answer."}))
    ended((GROUPS, "skipped", None, {"reason": "Not now."}))
    ended((GROUPS, "cancelled", 1, {}))
    ended((GROUPS, "interrupted", None, {"reason": "Not started."}))
    ended((GROUPS, "succeeded", 1, {"preview": True}))
    assert standing() == [bad]
    turn_on(ROSTERS)
    assert standing() == []
    turn_on(GROUPS)
    ended((GROUPS, "succeeded", 1, {}))
    assert standing() == []


def test_a_job_that_was_cut_off(loop):  # noqa: F811
    """What it did isn't known, and a person is to look, until it runs to an
    end again. The failure before it still stands."""
    turn_on(GROUPS)
    cut = ("Google Groups sync was interrupted", queue.LEFT_RUNNING)
    interrupted = (GROUPS, "interrupted", 1, {"reason": queue.LEFT_RUNNING})
    ended((GROUPS, "succeeded", 4, {}))
    ended(interrupted)
    assert standing() == [cut]
    ended((GROUPS, "failed", 4, {"reason": "No answer."}))
    assert titles() == ["Google Groups sync failed"]
    ended(interrupted)
    ended((GROUPS, "interrupted", None, {"reason": "Not started."}))
    assert standing() == [("Google Groups sync failed", "No answer."), cut]
    ended((GROUPS, "succeeded", 4, {}))
    assert standing() == []


def test_a_paused_job(dashboard):
    """For as long as it is, with why it ended the last time, in place of the
    alert that it failed. Its module's row says so too."""
    dashboard.enter("paused")
    ((title, text),) = standing()
    assert title == "Ministry rosters sync is paused"
    assert "The last time: It was stopped by the server" in text
    shown = row(dashboard.read("dash-modules", address="/"), "Ministry rosters")
    assert shown.startswith("Ministry rosters On Paused Failed")
    JobCrashes.objects.all().delete()
    assert titles() == ["Ministry rosters sync failed"]


def test_a_job_that_could_not_be_stopped(loop):  # noqa: F811
    """Until Sync is restarted, whatever it did before."""
    turn_on(GROUPS)
    run_of((GROUPS, "running", 0, {"stuck": True}), ago=5)
    ((title, text),) = standing()
    assert title == "Google Groups sync could not be stopped"
    assert text.startswith(
        "It may still be running. No job of this module runs until Sync is restarted."
    )
    # It may be running all the same once it is off.
    turn_on()
    ((title, text),) = standing()
    assert title == "Google Groups sync could not be stopped"
    assert text.startswith("It was turned off since, but may still be running")


def test_a_download_that_could_not_be_stopped(loop):  # noqa: F811
    """It holds up the jobs of other modules too."""
    turn_on(DOWNLOAD)
    planted(DOWNLOAD, stuck=True)
    ((_, text),) = standing()
    assert "No job of this module, and none that needs its data, runs until" in text


def test_skips_behind_another_job_that_could_not_be_stopped(loop):  # noqa: F811
    """The stuck job is of the same module, and not the one that is skipped."""
    turn_on(DOWNLOAD, CONTACTS, REPORT)
    stuck = planted(CONTACTS, stuck=True)
    skips(REPORT, 3)
    title, text = standing()[1]
    assert title == "Unsubscribed report was skipped three times in a row"
    assert text == (
        f"Constant Contact sync could not be stopped in run {stuck.run_id} and may "
        "still be running."
    )


def test_a_module_with_a_job_that_could_not_be_stopped(dashboard):
    """Its row says that before all else, also what went worse since."""
    turn_on(DOWNLOAD, CONTACTS, REPORT)
    run_of((CONTACTS, "running", 0, {"stuck": True}), ago=5)
    ended((REPORT, "failed", 4, {"reason": "No."}), ago=3)
    html = dashboard.read("dash-modules", address="/")
    shown = row(html, "Constant Contact")
    assert shown.startswith("Constant Contact On Can't be stopped")


def test_why_a_job_is_paused_when_sync_itself_crashed(loop):  # noqa: F811
    """What ended it last, and not the failure before that."""
    turn_on(GROUPS)
    ended((GROUPS, "failed", 4, {"reason": "No answer."}))
    ended((GROUPS, "interrupted", 1, {"reason": queue.LEFT_RUNNING}))
    JobCrashes.objects.create(
        module=GROUPS.module, job=GROUPS.job, crashes=3, paused_at=timezone.now()
    )
    ((title, text),) = standing()
    assert title == "Google Groups sync is paused"
    assert f"The last time: {queue.LEFT_RUNNING}" in text and "No answer" not in text


def test_what_is_red_comes_first(loop):  # noqa: F811
    """However the alerts are found."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    ended((DOWNLOAD, "interrupted", 1, {"reason": queue.LEFT_RUNNING}))
    ended((ROSTERS, "failed", 4, {"reason": "No."}))
    found = [(each.level, each.title) for each in alerts.standing(catalog.entries())]
    assert found == [
        ("danger", "Ministry rosters sync failed"),
        ("warning", "ParishSoft download was interrupted"),
    ]


def test_a_new_alert_is_said(dashboard):
    """By a screen reader, as it comes."""
    html = dashboard.read(address="/")
    assert re.search(r'<div id="dash-alerts" aria-live="polite" ', html)


def skips(key, count):
    """That a job was skipped so many times in a row."""
    JobClock.objects.create(
        module=key.module,
        job=key.job,
        schedule="every 1h",
        settled_at=timezone.now(),
        skips=count,
    )


def test_three_skips_in_a_row(loop):  # noqa: F811
    """One alert for all the jobs with the same reason, after those in red."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CONTACTS)
    for _ in range(3):
        failed_download()
    skips(GROUPS, 3)
    skips(ROSTERS, 4)
    skips(CONTACTS, 2)
    reason = f"ParishSoft download failed: {REFUSED}"
    both = "Google Groups sync and Ministry rosters sync"
    assert standing() == [
        ("ParishSoft download failed", REFUSED),
        (f"{both} were skipped three times in a row", reason),
    ]
    JobClock.objects.filter(module=ROSTERS.module).update(skips=0)
    assert titles()[1] == "Google Groups sync was skipped three times in a row"
    JobCrashes.objects.create(
        module=DOWNLOAD.module, job=DOWNLOAD.job, crashes=3, paused_at=timezone.now()
    )
    # What it waits for is paused, which says enough.
    assert titles() == ["ParishSoft download is paused"]


@pytest.mark.parametrize("off", ["the job", "its module"])
def test_a_paused_download_that_is_off_silences_nothing(loop, monkeypatch, off):  # noqa: F811
    """Through the queue itself: three crashes pause it, and somebody turns it
    off. Then it has no alert of its own, and every job that needs it is
    skipped: that is told, on the page and once by a notification."""
    sent, hour = [], timedelta(hours=1)
    monkeypatch.setattr(queue, "alert", lambda level, *words: sent.append(words))
    now = NOW
    monkeypatch.setattr(alerts.timezone, "now", lambda: now)
    monkeypatch.setattr(alerts, "STARTED", now)
    LogHealth.objects.create(pk=1, findings={}, checked_at=now)
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(now)
    for _ in range(3):
        queue.finish(planted(DOWNLOAD), "failed", now, reason="Died.", crashed=True)
    title, text = "Google Groups sync was skipped", "ParishSoft download is off."
    assert titles() == ["ParishSoft download is paused"]

    def hours(count):
        """Let Google Groups be due so many times."""
        nonlocal now
        for _ in range(count):
            now += hour
            assert queue.tick(now) and queue.start_next(now, 1) is None

    hours(4)
    assert titles() == ["ParishSoft download is paused"] and len(sent) == 1
    if off == "the job":
        setting(DOWNLOAD, enabled=False)
    else:
        ModuleState.objects.filter(module=DOWNLOAD.module).update(enabled=False)
    hours(3)
    assert standing() == [(f"{title} three times in a row", text)]
    hours(4)
    assert standing() == [(f"{title} three times in a row", text)]
    assert sent[1:] == [(f"{title} 3 times in a row", text)]


def test_the_reason_of_skips_is_todays(loop):  # noqa: F811
    """Not why the job was skipped once: that may be over. A time that was let
    go is no skip, and its words are no reason."""
    turn_on(DOWNLOAD, GROUPS)
    skips(GROUPS, 3)
    title = "Google Groups sync was skipped three times in a row"
    over = "What was in the way then no longer is, so its next run can go ahead."
    failed_download()
    gone = {"reason": "It was due at 7:00 AM, but Sync couldn't start it then."}
    ended((GROUPS, "skipped", None, gone))
    assert standing()[1] == (title, f"ParishSoft download failed: {REFUSED}")
    ended((DOWNLOAD, "timed_out", 4, {"reason": "Too slow."}))
    assert standing()[1] == (title, "ParishSoft download timed out: Too slow.")
    ended((DOWNLOAD, "succeeded", 4, {}))
    assert standing() == [(title, over)]
    setting(DOWNLOAD, enabled=False)
    assert standing() == [(title, "ParishSoft download is off.")]
    setting(DOWNLOAD, enabled=True)
    run = run_of((GROUPS, "queued", None, {}), started=False)
    words = f"Google Groups sync is still waiting to start in run {run.pk}."
    assert standing() == [(title, words)]


@pytest.fixture
def late(loop, monkeypatch):  # noqa: F811
    """Google Groups, due each hour, was last seen to this long ago, by a Sync
    that has run for longer."""
    now = datetime(2027, 1, 4, 13, 20, tzinfo=UTC)  # 8:20 in New York
    monkeypatch.setattr(alerts.timezone, "now", lambda: now)
    monkeypatch.setattr(alerts, "STARTED", now - timedelta(days=1))
    LogHealth.objects.create(pk=1, findings={}, checked_at=now)
    turn_on(DOWNLOAD, GROUPS)
    skips(GROUPS, 0)

    def since(**ago):
        """Set it."""
        JobClock.objects.update(settled_at=now - timedelta(**ago))

    since.now = now
    return since


def test_a_time_that_the_scheduler_did_not_see(late, monkeypatch):
    """Only after ten minutes, as it looks every few seconds. Not for a time
    before this Sync began, which is caught up or let go at its first look."""
    alert = (
        "Google Groups sync is late",
        "It was due at 8:00 AM, and Sync hasn't started it. Ask your IT "
        "administrator to restart Sync.",
    )
    late(minutes=19)
    assert standing() == []
    late(minutes=21)
    assert standing() == [alert]
    monkeypatch.setattr(alerts, "STARTED", late.now - timedelta(minutes=9))
    assert standing() == []
    monkeypatch.setattr(alerts, "STARTED", late.now - timedelta(minutes=11))
    assert standing() == [alert]
    # It counts from a new schedule once the scheduler has seen that.
    setting(GROUPS, schedule="every 2h")
    assert standing() == []
    setting(GROUPS, enabled=False, schedule="every 1h")
    assert standing() == []


def test_an_update_makes_no_job_late(late, loop, settings):  # noqa: F811
    """For as long as it may wait and then take, and a little longer: until
    the scheduler has looked at the times again."""
    CoreSettings.objects.update(drain_limit_minutes=60)
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating\n")
    late(minutes=139)
    assert standing() == []
    late(minutes=141)
    assert titles() == ["Google Groups sync is late"]
    late(minutes=139)
    settings.SYNC_MAINTENANCE_FILE.unlink()
    loop.drains = 3600
    assert standing() == []
    loop.drains = None
    assert titles() == ["Google Groups sync is late"]


def test_the_database_can_not_be_used(late, loop):  # noqa: F811
    """For longer than another writer holds it. Then no job can be called
    late, and what the rest says may be old."""
    late(minutes=90)
    loop.seconds_unsure = 29
    assert titles() == ["Google Groups sync is late"]
    loop.seconds_unsure = 30
    ((title, text),) = standing()
    assert title == "No job can start" and "may be old" in text
    setting(GROUPS, enabled=False)
    setting(DOWNLOAD, enabled=False)
    assert standing() == []


def test_a_scheduler_that_hangs(late, loop):  # noqa: F811
    """Then it sees no new schedule and no job that is turned on either, so
    nothing but its own silence tells that they are late. One alert says it
    for all of them, in words that stay the same."""
    late(minutes=90)
    loop.seconds_silent = 299
    assert titles() == ["Google Groups sync is late"]
    setting(GROUPS, schedule="every 2h")
    turn_on(DOWNLOAD, GROUPS, ROSTERS, schedule="every 2h")
    assert standing() == []
    loop.seconds_silent = 300
    ((title, text),) = alert = standing()
    assert title == "No job can start" and "for more than 5 minutes" in text
    loop.seconds_silent = 9000
    assert standing() == alert
    turn_on()
    assert standing() == []


def test_no_job_can_run(loop, monkeypatch):  # noqa: F811
    """Not in Sync's own container, or with a time zone that it doesn't know;
    with no job on, that is no matter."""
    monkeypatch.setattr(queue, "_reported_zone", None)
    CoreSettings.objects.update(timezone="Mars/Olympus")
    turn_on()
    assert standing() == []
    turn_on(GROUPS)
    assert titles() == ["No scheduled job can run"]
    monkeypatch.setattr(scheduler, "_loop", None)
    monkeypatch.setattr(scheduler, "here", lambda: False)
    assert titles() == ["No job can run"]


def test_something_a_rule_uses_is_missing(dashboard):
    """For as long as it is, by its last name, with the rule that uses it."""
    dashboard.enter("gone")
    (title, text) = standing()[-1]
    assert title == "Google Groups uses something that can't be found"
    assert "Ministry 4417 ('Lectors') is no longer found in ParishSoft" in text
    assert "It is used by rule 'lectors@example.org'." in text
    assert text.endswith("fixed, a rule that uses it fails and removes nothing.")
    assert "Open Google Groups" in dashboard.shown()
    # A module that is off runs no rule.
    on = ModuleState.objects.filter(module=GROUPS.module)
    on.update(enabled=False)
    assert titles() == ["ParishSoft download failed"]
    on.update(enabled=True)
    assert len(titles()) == 2
    EntityName.objects.update(missing_since=None)
    assert titles() == ["ParishSoft download failed"]


def test_a_rule_that_is_off_misses_nothing(dashboard):
    """It doesn't run, so it can't fail."""
    dashboard.enter("gone")
    missing = "Google Groups uses something that can't be found"
    assert missing in titles()
    revision = ConfigRevision.objects.get(module=GROUPS.module)
    revision.document["rules"][0]["enabled"] = False
    rewrite_revision(revision)
    assert titles() == ["ParishSoft download failed"]


def test_nothing_is_missing_before_a_service_has_answered(dashboard):
    """Sync knows nothing of what the rules use then."""
    dashboard.enter("gone")
    EntityName.objects.all().delete()
    assert titles() == ["ParishSoft download failed"]


def test_settings_that_were_not_updated(dashboard):
    """The module's state says Broken, and the alert why."""
    dashboard.enter("well")
    ModuleState.objects.filter(module=GROUPS.module).update(
        enabled=False, upgrade_error="the rule 'Choir' has no group."
    )
    ((title, text),) = standing()
    assert title == "Google Groups is off: its settings couldn't be updated"
    assert text == "The rule 'Choir' has no group."
    shown = row(dashboard.read("dash-modules", address="/"), "Google Groups")
    assert shown.startswith("Google Groups Broken")
    # Where the update is given up for it, the module stays on.
    ModuleState.objects.filter(module=GROUPS.module).update(enabled=True)
    assert titles() == ["Google Groups: its settings couldn't be updated"]


def test_storage(loop):  # noqa: F811
    """What log retention found."""
    values = {"free": 10**9, "threshold": 2 * 10**9, "since": "2027-01-01"}
    LogHealth.objects.create(
        pk=1, findings={health.LOW_DISK: values}, checked_at=timezone.now()
    )
    ((title, text),) = standing()
    assert title == "Disk space is low" and "has only 954 MB free" in text


def test_log_retention_that_has_stopped(loop, monkeypatch):  # noqa: F811
    """It makes a pass each hour. A night without one isn't said, nor is the
    time that Sync was off, until its first pass must have ended."""
    now, hour = timezone.now(), timedelta(hours=1)
    monkeypatch.setattr(alerts, "STARTED", now - 30 * 24 * hour)
    monkeypatch.setattr(alerts.timezone, "now", lambda: now)
    title = "Old logs are no longer deleted"
    assert titles() == [title]  # never since
    assert "for some time" in standing()[0][1]
    last = LogHealth.objects.create(pk=1, findings={}, checked_at=now - 23 * hour)
    assert titles() == []
    LogHealth.objects.filter(pk=last.pk).update(checked_at=now - 25 * hour)
    assert titles() == [title]
    monkeypatch.setattr(alerts, "STARTED", now - hour)
    assert titles() == []
    monkeypatch.setattr(alerts, "STARTED", now - 3 * hour)
    assert titles() == [title]
    # What it found still stands, but for how much of the disk was free then.
    cap = {"size": 3 * 10**9, "cap": 2 * 10**9, "since": "2027-01-01"}
    disk = {"free": 10**9, "threshold": 2 * 10**9, "since": "2027-01-01"}
    found = LogHealth.objects.filter(pk=last.pk)
    found.update(findings={health.OVER_CAP: cap, health.LOW_DISK: disk})
    assert titles() == [title, "Log storage needs attention"]
    found.update(checked_at=now)
    assert titles() == ["Log storage needs attention", "Disk space is low"]


def test_a_year_of_runs_costs_no_more(dashboard):
    """As many queries as after a day, each of them through an index."""
    dashboard.enter("failed")

    def asked():
        """The page's queries on runs and steps."""
        with CaptureQueriesContext(connection) as found:
            dashboard.read(address="/")
        return [each["sql"] for each in found if "sync_jobs_" in each["sql"]]

    day = asked()
    now = timezone.now()
    runs = Run.objects.bulk_create(
        Run(kind="schedule", queued_at=now, ended_at=now, outcome="succeeded")
        for _ in range(9000)
    )
    Step.objects.bulk_create(
        Step(
            run=run,
            position=1,
            module=GROUPS.module,
            job=GROUPS.job,
            asked=True,
            preview=False,
            state="succeeded",
            started_at=now,
            ended_at=now,
        )
        for run in runs
    )
    year = asked()
    assert len(year) <= len(day)
    for sql in year:
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN QUERY PLAN " + sql)
            plan = " / ".join(row[3] for row in cursor.fetchall())
        # The newest runs are read from the end of the table, which a limit
        # stops.
        full = re.search(r"SCAN sync_jobs_(run|step)", plan)
        assert not full or "LIMIT" in sql, (sql, plan)


@pytest.fixture
def updater(settings, tmp_path, monkeypatch):
    """Have the server's updater say this of updates, with 1.0.0 running."""
    monkeypatch.setattr(updates, "VERSION", "1.0.0")
    monkeypatch.setattr(updates, "_logged", "")
    settings.SYNC_UPDATE_STATUS = tmp_path / "update-status.json"

    def says(**fields):
        """Its file, whole."""
        text = json.dumps({"format": 1, "product": "sync", **fields})
        settings.SYNC_UPDATE_STATUS.write_text(text + "\n")

    return says


def mark(release, **fields):
    """The updater's note that a release failed."""
    return {
        "release": f"sync-v{release}",
        "time": "2027-01-02T09:10:00Z",
        "step": "migrate",
        "outcome": "rolled back",
    } | fields


def test_an_update_that_a_person_has_to_finish(dashboard, updater, settings):
    """One alert, also if its release is marked as failed. It says what the jobs do
    meanwhile."""
    updater(held_for_person=True, failed=mark("2.0.0"))
    (alert,) = alerts.standing(catalog.entries())
    assert alert.title == "An update of Sync did not finish"
    assert alert.level == "danger"
    assert alert.text.startswith("Sync goes on working meanwhile. Ask ")
    assert "/var/log/parishkit/sync-update.log" in alert.text
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating")
    assert "No job starts until" in standing()[0][1]
    assert "An update of Sync did not finish" in dashboard.shown()
    # No page of Sync says more of it, so it leads to none.
    html = dashboard.read("dash-alerts", address="/")
    assert "dash-notice-update" in html and "dash-alert-update" not in html
    assert 'href=""' not in html
    updater(held_for_person=False, failed=None)
    assert titles() == []


def test_a_release_that_could_not_be_installed(dashboard, updater):
    """With the day, so that it is no new fault after weeks; until that release or a
    newer one runs."""
    updater(held_for_person=False, failed=mark("2.0.0"))
    (alert,) = alerts.standing(catalog.entries())
    assert alert.title == "Sync 2.0.0 could not be installed"
    assert alert.level == "warning" and alert.at == datetime(
        2027, 1, 2, 9, 10, tzinfo=UTC
    )
    assert alert.text == (
        "Sync 1.0.0 goes on working as before. Ask your IT administrator to look: "
        "what went wrong is in the log on the server, "
        "/var/log/parishkit/sync-update.log. This message stays until an update "
        "succeeds."
    )
    html = dashboard.read("dash-alerts", address="/")
    assert 'id="dash-alert-release"' in html
    assert "2.0.0 could not be installed on Jan 2" in dashboard.shown()


@pytest.mark.parametrize(
    ("outcome", "told"),
    [
        ("rolled back from", []),
        ("failed, then rolled back from", ["Sync 2.0.0 could not be installed"]),
        ("left for a person", ["Sync 2.0.0 could not be installed"]),
        ("a word of a later updater", ["Sync 2.0.0 could not be installed"]),
        (None, ["Sync 2.0.0 could not be installed"]),
    ],
)
def test_a_release_that_a_person_went_back_from_did_not_fail(
    dashboard, updater, outcome, told
):
    """It ran. An outcome that is not known stays a failure."""
    updater(held_for_person=False, failed=mark("2.0.0", outcome=outcome))
    assert titles() == told


@pytest.mark.parametrize(
    "failed",
    [
        1,
        mark("2.0.0", time="yesterday"),
        mark("2.0"),
        mark("1.0.0"),
        mark("0.9.0"),
        mark("2.0.0", outcome="rolled back from"),
    ],
)
def test_a_mark_that_says_nothing_hides_no_change_that_waits(
    dashboard, updater, failed
):
    updater(held_for_person=True, failed=failed)
    assert titles() == ["An update of Sync did not finish"]


@pytest.mark.parametrize("running", ["2.0.0", "2.0.1", "10.0.0"])
def test_a_failed_release_is_over_once_it_or_a_newer_one_runs(
    dashboard, updater, monkeypatch, running
):
    updater(held_for_person=False, failed=mark("2.0.0"))
    monkeypatch.setattr(updates, "VERSION", running)
    assert titles() == []


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{",
        b"[]",
        b"\xff",
        b"[" * 60000,
        b'{"held_for_person": true}',
        b'{"format": 2, "held_for_person": true}',
        b'{"format": 1, "held_for_person": "yes", "failed": 1}',
        b'{"format": 1, "failed": {"release": "sync-v2.0.0"}}',
        b'{"format": 1, "failed": {"release": "2.0", "time": "2027-01-02T09:10:00Z"}}',
        b'{"format": 1, "held_for_person": true, "x": "' + b"x" * 70000 + b'"}',
    ],
)
def test_what_the_updater_does_not_say_plainly_is_no_alert(
    dashboard, updater, settings, data
):
    """Nor is a file that is not there, as before the first run."""
    assert titles() == []
    settings.SYNC_UPDATE_STATUS.write_bytes(data)
    assert titles() == []


def test_a_status_file_that_cannot_be_used_is_logged_once(
    dashboard, updater, settings, caplog
):
    """Not at every look, but again once it was well, or is bad in another way."""

    def logged():
        caplog.clear()
        with caplog.at_level(logging.WARNING, "parishkit.sync.updates"):
            assert titles() == titles() == []
        return [each.getMessage() for each in caplog.records]

    path = settings.SYNC_UPDATE_STATUS
    assert logged() == []  # None is there before the first run.
    path.write_bytes(b"{")
    (said,) = logged()
    assert "can't be read: it is damaged" in said and logged() == []
    path.unlink()
    path.mkdir()
    (said,) = logged()
    assert "Is a directory" in said and logged() == []
    path.rmdir()
    updater(held_for_person=False, failed=None)
    assert logged() == []
    for _ in range(2):
        updater(held_for_person=False, failed=mark("2.0"))
        assert len(logged()) == 1 and logged() == []
        # A mark that is settled is a good one.
        updater(held_for_person=False, failed=mark("1.0.0"))
        assert logged() == []


def test_a_file_nested_too_deep_for_python_is_damaged(
    dashboard, updater, settings, monkeypatch
):
    """How deep that is differs between versions of Python, so it is a stub's."""

    def loads(_):
        raise RecursionError("maximum recursion depth exceeded")

    updater(held_for_person=True, failed=None)
    monkeypatch.setattr(updates.json, "loads", loads)
    assert updates.status() == updates.Status()
