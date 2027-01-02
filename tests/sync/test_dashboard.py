"""The Dashboard's view and its alerts (#2214 task 10.2)."""

import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.sync import scheduler
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import alerts, catalog, queue
from parishkit.sync.jobs.models import JobClock, JobCrashes, Run, Step
from parishkit.sync.logbook import health
from parishkit.sync.logbook.models import LogHealth
from parishkit.sync.modules.models import EntityName, ModuleState

from .planned_jobs import CONTACTS, DOWNLOAD, GROUPS, ROSTERS, turn_on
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
    assert row(html, "Calendars") == "Calendars Off No recent run Not scheduled"
    assert dashboard.shown("dash-running") == "Nothing is running."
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
    assert "Running since" in row(
        dashboard.read("dash-modules", address="/"), "Google Groups"
    )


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
    """A cancelled or skipped run after it changes nothing; one that was
    interrupted, or a job turned off, has none."""
    turn_on(GROUPS)
    ended((GROUPS, state, 4, {"reason": "No answer."}))
    ended((GROUPS, "skipped", None, {"reason": "Not now."}))
    ended((GROUPS, "cancelled", 1, {}))
    assert standing() == [(f"Google Groups sync {words}", "No answer.")]
    turn_on(ROSTERS)
    assert standing() == []
    turn_on(GROUPS)
    ended((GROUPS, "interrupted", 1, {"reason": "Sync ended."}))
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
    assert "until Sync is restarted" in text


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
    EntityName.objects.update(missing_since=None)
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


def test_storage(loop):  # noqa: F811
    """What log retention found."""
    values = {"free": 10**9, "threshold": 2 * 10**9, "since": "2027-01-01"}
    LogHealth.objects.create(
        pk=1, findings={health.LOW_DISK: values}, checked_at=timezone.now()
    )
    ((title, text),) = standing()
    assert title == "Disk space is low" and "has only 954 MB free" in text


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
