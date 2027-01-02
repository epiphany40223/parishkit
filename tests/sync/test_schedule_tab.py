"""The Schedule tab of a module's page (#2214 task 11): what each job's part shows,
what its choices mean, and what its Save stores and refuses."""

import re
from html import unescape
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from parishkit.sync import scheduler
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, settings_views
from parishkit.sync.jobs import settings as job_settings
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import JobSetting, Run
from parishkit.sync.modules.models import ModuleState

from .planned_jobs import CONTACTS, DOWNLOAD, GROUPS, NOW, REPORT, ROSTERS, setting
from .runs_states import STATES, FakeLoop

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]

ADMIN = "admin@example.org"
CRON = re.compile(r"\bcron|crontab|\* \*", re.IGNORECASE)


@pytest.fixture
def tab(signed_in, settings, monkeypatch):
    """The tab of the modules, with Google Groups and Constant Contact on."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)
    for module in (DOWNLOAD.module, GROUPS.module, CONTACTS.module):
        ModuleState.objects.create(module=module, enabled=True)

    def page(key):
        """A job's part of its module's page."""
        answer = signed_in.get(f"/modules/{key.module}/?tab=schedule")
        assert answer.status_code == 200
        html = answer.content.decode()
        start = html.index(f'id="sched-{key.job}"')
        return unescape(html[start : html.index("</section>", start)])

    def read(key, region, **query):
        """One of its regions, as the page's own read gets it."""
        headers = {"X-ParishKit-Read": "passive", "X-ParishKit-Region": region}
        answer = signed_in.get(address(key), query, headers=headers)
        assert answer.status_code == 200 and answer["X-ParishKit-Region"] == region
        return unescape(answer.content.decode())

    def form(key):
        """What its form would send if nothing were changed."""
        values = job_settings.saved(key)
        return job_settings.fields(values) | {"version": job_settings.version(values)}

    def save(key, **changed):
        """Save its form with these fields changed."""
        headers = {"X-ParishKit-Region": f"sched-{key.job}"}
        return signed_in.post(address(key), form(key) | changed, headers=headers)

    return SimpleNamespace(
        page=page,
        read=read,
        form=form,
        save=save,
        loop=loop,
        enter=lambda name: STATES[name](loop, settings),
    )


def address(key):
    """Where a job's form is sent."""
    return f"/runs/{key.module}/{key.job}/settings/"


@pytest.mark.parametrize(
    "key,words",
    [
        (GROUPS, "Default: every hour, for at most 10 minutes, or 2 minutes without"),
        (REPORT, "Default: Mondays at 6:00 AM, for at most"),
        (DOWNLOAD, "Default: for at most 10 minutes, or 2 minutes without progress."),
    ],
)
def test_the_modules_own_values_in_words(tab, key, words):
    """Within a sentence, but a day keeps its capital."""
    assert words in tab.page(key)


def said(answer):
    """The words for the status line."""
    return unquote(answer["X-ParishKit-Status"])


def words(html):
    """What a person reads of some markup."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def checked(html):
    """The values of the choices that are made."""
    return re.findall(r'<input type="radio"[^>]* value="(\w+)"[^>]* checked>', html)


def stored(key):
    """What is kept of a job's settings, or nothing."""
    return (
        JobSetting.objects.filter(module=key.module, job=key.job)
        .values_list("enabled", "schedule", "timeout", "stall_timeout")
        .first()
    )


# ---- What is shown -----------------------------------------------------------


def test_every_job_has_its_part(tab, signed_in):
    """In the manifest's order, each with its own form and Run now."""
    html = signed_in.get("/modules/constant-contact/?tab=schedule").content.decode()
    order = ["sync", "unsubscribed-report"]
    assert re.findall(r'<form[^>]* data-sched="([a-z-]+)"', html) == order
    assert re.findall(r'<button[^>]* id="sched-run-([a-z-]+)"', html) == order


@pytest.mark.parametrize(
    ("schedule", "kind"),
    [
        ("every 15m", "minutes"),
        ("every 4h", "hours"),
        ("daily 07:30", "daily"),
        ("weekly tue 06:00", "weekly"),
    ],
)
def test_a_form_shows_what_is_saved(tab, schedule, kind):
    """Each of the four, and no word of the notation that it is stored in."""
    setting(GROUPS, schedule=schedule)
    html = tab.page(GROUPS)
    assert checked(html) == ["on", kind]
    assert schedule not in html and not CRON.search(html)


def test_a_saved_form_sends_back_what_it_was_made_from(tab):
    """So a save of nothing changes nothing, whatever the schedule."""
    for schedule in ("every 15m", "every 4h", "daily 07:30", "weekly tue 06:00"):
        setting(GROUPS, schedule=schedule)
        before = job_settings.saved(GROUPS)
        declared = catalog.declared(*GROUPS)
        assert job_settings.read(tab.form(GROUPS), declared, before) == (before, {})


def test_a_producer_has_no_schedule(tab):
    """It says when it runs, and what becomes of the others if it is off."""
    html = tab.page(DOWNLOAD)
    assert 'name="kind"' not in html
    assert "When it is off, the job doesn't run, and jobs that need its" in html
    assert "When another job needs its data" in tab.page(DOWNLOAD)


def test_why_none_is_next(tab):
    """The module is off, the job is off, it is paused, or its zone is unknown."""
    assert "None, as the module is off" in tab.page(ROSTERS)
    setting(GROUPS, enabled=False)
    html = tab.page(GROUPS)
    assert "None, as the job is off" in html and checked(html)[0] == "off"
    assert "It is off." in html
    setting(GROUPS, enabled=None)
    CoreSettings.objects.update(timezone="Mars/Olympus")
    assert "Time zone not chosen" in tab.page(GROUPS)


def test_a_job_whose_data_no_one_makes(tab):
    """It would be skipped at its time, so none is promised, saved or not."""
    setting(DOWNLOAD, enabled=False)
    html = tab.page(GROUPS)
    assert "ParishSoft download is off" in html and '<time datetime=""' not in html
    assert "next" not in meaning(kind="hours", hours="4")


def test_the_form_names_its_time_zone(tab):
    """The browser's may be another. Without one chosen, Sync uses UTC."""
    assert "the parish's time zone, Eastern (New York)." in words(tab.page(GROUPS))
    CoreSettings.objects.update(timezone="")
    html = words(tab.page(GROUPS))
    assert "Times are UTC until the parish's time zone is chosen in Settings" in html


def test_a_paused_job_is_turned_back_on_here(tab, signed_in):
    """Its button goes, and Run now beside it has the focus."""
    tab.enter("paused")
    assert "It crashed three times in a row" in tab.page(ROSTERS)
    answer = signed_in.post(
        "/runs/rosters/sync/turn-on/",
        headers={"X-ParishKit-Region": "sched-state-sync"},
    )
    html = answer.content.decode()
    assert said(answer) == "Ministry rosters sync was turned back on."
    assert "sched-turn-on-sync" not in html and "data-inplace-focus" in html
    assert answer["X-ParishKit-Region"] == "sched-state-sync"


def test_run_now_answers_for_the_tab(tab, signed_in):
    """With the job's own state, not with the Runs page's table."""
    answer = signed_in.post(
        "/runs/google-groups/sync/run/",
        headers={"X-ParishKit-Region": "sched-state-sync"},
    )
    assert said(answer) == f"Run {Run.objects.get().pk} was put in line."
    html = answer.content.decode()
    assert "It is in line." in html and "runs-jobs" not in html


# ---- What the choices mean ---------------------------------------------------


@pytest.mark.parametrize(
    ("schedule", "times"),
    [
        (
            "every 4h",
            "12:00 AM, 4:00 AM, 8:00 AM, 12:00 PM, 4:00 PM and 8:00 PM",
        ),
        ("every 5h", "12:00 AM, 5:00 AM, 10:00 AM, 3:00 PM and 8:00 PM"),
        ("every 23h", "12:00 AM and 11:00 PM"),
        ("every 3h", "12:00 AM, 3:00 AM, 6:00 AM and so on"),
        ("every 45m", "12:00 AM, 12:45 AM, 1:30 AM and so on"),
        ("daily 07:00", ""),
    ],
)
def test_the_times_of_an_interval(schedule, times):
    """All of them up to six, else the first ones."""
    from parishkit.sync.jobs.schedule import parse

    assert parse(schedule).times_words() == times


def meaning(key=GROUPS, **changed):
    """What a form with these fields changed means, on a Monday at 7:02 AM."""
    fields = job_settings.fields(job_settings.saved(key)) | changed
    return settings_views.means(key, fields, NOW)


@pytest.mark.parametrize(
    ("changed", "due"),
    [
        ({"kind": "minutes", "minutes": "15"}, "today at 7:15 AM"),
        ({"kind": "hours", "hours": "4"}, "today at 8:00 AM"),
        ({"kind": "daily", "daily_at": "07:00"}, "tomorrow at 7:00 AM"),
        (
            {"kind": "weekly", "day": "thu", "weekly_at": "18:30"},
            "Thursday, January 7, at 6:30 PM",
        ),
    ],
)
def test_when_it_would_run_next(tab, changed, due):
    """In the parish's time zone, before anything is saved."""
    found = meaning(**changed)
    assert found["next"] == f"If you save this, it runs next {due}."
    missed = (
        "If Sync is down at that time, the job runs once Sync is back, unless its "
        "next run is less than 2 hours away."
    )
    assert found["missed"] == (missed if changed["kind"] in ("daily", "weekly") else "")


def test_what_else_a_choice_means(tab):
    """Nothing of what is saved already or can't be saved."""
    assert "next" not in meaning()
    assert meaning(kind="minutes", minutes="90") == {}
    assert meaning(on="off")["next"] == "If you save this, it no longer runs."
    off = meaning(ROSTERS, kind="hours", hours="4")["next"]
    assert off == "Saved, and with the module on, it would run next today at 8:00 AM."
    CoreSettings.objects.update(timezone="Mars/Olympus")
    assert "next" not in meaning(kind="hours", hours="4")


def test_the_page_asks_what_a_choice_means(tab):
    """As schedule.js does after an edit. It saves nothing."""
    html = tab.read(GROUPS, "sched-means-sync", on="on", kind="hours", hours="4")
    assert "Each day at 12:00 AM, 4:00 AM" in html
    assert "If you save this, it runs next" in html
    assert stored(GROUPS) is None


# ---- Saving ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "schedule"),
    [
        ({"kind": "minutes", "minutes": "20"}, "every 20m"),
        ({"kind": "hours", "hours": " 4 "}, "every 4h"),
        ({"kind": "daily", "daily_at": "06:45"}, "daily 06:45"),
        ({"kind": "weekly", "day": "sun", "weekly_at": "21:00"}, "weekly sun 21:00"),
    ],
)
def test_save_a_schedule(tab, changed, schedule):
    """Only what differs is kept, with who changed it, and it holds at once."""
    answer = tab.save(GROUPS, **changed)
    assert (answer.status_code, said(answer)) == (200, "Saved.")
    assert stored(GROUPS) == (None, schedule, None, None)
    assert catalog.entries()[GROUPS].schedule.text == schedule
    assert tab.loop.woken == 1
    event = AuditRecord.objects.get(action="job.settings")
    assert (event.actor, event.module) == (ADMIN, GROUPS.module)
    assert event.details == {"schedule": {"from": "every 1h", "to": schedule}}


def test_what_stands_in_another_line_is_not_refused(tab):
    """Only the chosen line counts."""
    answer = tab.save(GROUPS, kind="hours", hours="2", minutes="abc", daily_at="")
    assert answer.status_code == 200
    assert stored(GROUPS)[1] == "every 2h"


def test_the_modules_own_values_keep_no_row(tab):
    """So a later version of the module can bring better ones."""
    setting(REPORT, enabled=False, schedule="every 4h", timeout=60, stall_timeout=60)
    own = job_settings.fields(job_settings.own(catalog.declared(*REPORT)))
    assert said(tab.save(REPORT, **own)) == "Saved."
    assert stored(REPORT) is None
    assert said(tab.save(REPORT)) == "Nothing changed: this was saved already."
    assert AuditRecord.objects.filter(action="job.settings").count() == 1


def test_turn_a_job_off(tab):
    """It no longer runs; its schedule stays for when it is on again."""
    words = "When it is off, the job doesn't run at all, not even with Run now."
    assert words in tab.page(GROUPS)
    setting(GROUPS, schedule="every 4h")
    assert said(tab.save(GROUPS, on="off")) == "Saved."
    assert stored(GROUPS)[:2] == (False, "every 4h")
    assert not catalog.entries()[GROUPS].on


@pytest.mark.parametrize(
    ("changed", "field", "text"),
    [
        (
            {"kind": "minutes", "minutes": "90"},
            "minutes",
            "Enter a whole number of minutes from 1 to 59.",
        ),
        (
            {"kind": "hours", "hours": "1.5"},
            "hours",
            "Enter a whole number of hours from 1 to 23.",
        ),
        ({"kind": "hours", "hours": "0"}, "hours", "from 1 to 23."),
        ({"kind": "daily", "daily_at": ""}, "daily_at", "Enter a time."),
        ({"kind": "weekly", "weekly_at": "25:00"}, "weekly_at", "Enter a time."),
        ({"kind": "weekly", "day": "fun"}, "day", "Choose a day."),
        ({"kind": "* * * * *"}, "kind", "Choose when it runs."),
        ({"timeout": "0"}, "timeout", "from 1 to 1,440."),
        ({"timeout": "²"}, "timeout", "from 1 to 1,440."),
        ({"timeout": "1441"}, "timeout", "from 1 to 1,440."),
        ({"stall_timeout": "11"}, "stall_timeout", "Enter at most 10"),
    ],
)
def test_a_refused_value(tab, changed, field, text):
    """It is marked at its field and listed above, and what was typed stays."""
    answer = tab.save(GROUPS, **changed)
    html = unescape(answer.content.decode())
    assert answer.status_code == 400
    assert re.search(r"<form[^>]* data-refused", html)  # Save stays available
    assert said(answer) == "Nothing was saved. Fix what is marked."
    line = re.search(rf'id="sched-sync-{field}-error">(.*?)</p>', html)[1]
    assert words(line).endswith(text) or text in words(line)
    (target,) = re.findall(r'href="#([\w-]+)" data-error-for="\1"', html)
    assert target == f"sched-sync-{field}" and f'id="{target}"' in html
    typed = changed.get(field)
    if typed and field not in ("day", "kind"):
        assert f'name="{field}" value="{typed}"' in html
    if "timeout" in field:
        assert '<details class="sched-limits" open>' in html
    assert stored(GROUPS) is None and not tab.loop.woken


def test_a_limit_that_is_no_whole_minute_is_kept(tab):
    """The form shows it as it is, and a save of something else keeps it."""
    setting(GROUPS, timeout=90, stall_timeout=45)
    assert tab.form(GROUPS)["timeout"] == "1.5"
    assert said(tab.save(GROUPS, kind="hours", hours="4")) == "Saved."
    assert stored(GROUPS) == (None, "every 4h", 90, 45)


def test_two_people_change_one_job(tab):
    """The second is refused, keeps the edits, and is refused again until the
    page is loaded anew."""
    shown = tab.form(GROUPS)["version"]
    tab.save(GROUPS, kind="hours", hours="4")
    for _ in range(2):
        answer = tab.save(GROUPS, kind="minutes", minutes="20", version=shown)
        html = unescape(answer.content.decode())
        assert answer.status_code == 409
        assert "someone else has changed this job" in html
        assert re.search(r"<form[^>]* data-stale", html)  # and Save doesn't
        assert 'name="minutes" value="20"' in html and checked(html)[1] == "minutes"
        assert f'name="version" value="{shown}"' in html
    assert stored(GROUPS)[1] == "every 4h"


def test_a_stored_schedule_that_cannot_be_used(tab):
    """An update left it. The module's own is in force and shown, and the next
    save clears it."""
    JobSetting.objects.create(module=GROUPS.module, job=GROUPS.job, schedule="every 4h")
    JobSetting.objects.update(schedule="0 */4 * * *")
    html = tab.page(GROUPS)
    assert checked(html) == ["on", "hours"] and not CRON.search(html)
    tab.save(GROUPS, timeout="20")
    assert stored(GROUPS) == (None, "", 1200, None)


def test_a_stored_schedule_of_a_job_that_now_makes_data(tab):
    """An update changed the job. Turning it off isn't refused for a value that
    the page doesn't show, and clears it."""
    JobSetting.objects.create(module=DOWNLOAD.module, job=DOWNLOAD.job)
    JobSetting.objects.update(schedule="every 4h")
    assert said(tab.save(DOWNLOAD, on="off")) == "Saved."
    assert stored(DOWNLOAD) == (False, "", None, None)


def test_nothing_is_saved_during_an_update(tab, settings):
    """The barrier refuses it."""
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to version 1.4.0\n")
    assert tab.save(GROUPS, kind="hours", hours="4").status_code == 503
    assert stored(GROUPS) is None


def test_who_may_not(tab, client, signed_in):
    """Nobody who isn't signed in, and no job that doesn't exist."""
    for unknown in (JobKey(GROUPS.module, "nothing"), JobKey("nothing", "sync")):
        assert signed_in.post(address(unknown), {"on": "off"}).status_code == 404
    client.logout()
    assert client.post(address(GROUPS), {"on": "off"}).status_code in (302, 401, 403)
    assert stored(GROUPS) is None
