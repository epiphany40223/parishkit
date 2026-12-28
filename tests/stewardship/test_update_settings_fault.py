"""Update settings that the updater can't use, as Home, System health and Updates
say it (#4058): the same words, for what an Administrator can do and then for the
IT person. ``host/test_settings_fault.py`` has the real files behind each state."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import update_notes, update_policy, update_status
from parishkit.stewardship.accounts import update_settings_form
from parishkit.stewardship.accounts import update_settings_views as views

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
READ = NOW - timedelta(minutes=5)
SETTINGS = update_settings_form.USUAL
Found = update_policy.Found
MISSING = Found(update_policy.MISSING, update_policy.MISSING)
DAMAGED = Found(update_policy.DAMAGED, "mark")
UNTRUSTED = Found(update_policy.DAMAGED, update_policy.DAMAGED)
NEWER = Found(update_policy.NEWER, "mark")
GOOD = Found(update_policy.KNOWN, "mark", SETTINGS, READ - timedelta(days=1))

CANNOT = "The server can’t use the saved update settings."
GONE = "The saved update settings are gone."
NOT_FOUND = "The saved update settings can’t be read or found."
COPY = "The server goes by the last ones that worked."
BARRED = "The server installs no updates, not even security fixes."
COMES_BACK = "If this comes back, the update log on the server says why."
SEE_LOG = "The update log on the server says why."
UPDATE_SITE = "A newer version saved them. Update this site, or write them again."
FOLDER = "Follow “The update policy” in the deployment guide."
SEE_UPDATES = '<a href="/admin/system/updates/">See Updates</a>'


def report(copy, trouble=None):
    """An updater without the file, with its last good ``copy`` or none."""
    in_use = update_status.InUse(
        "last good copy" if copy else "default", SETTINGS, READ, barred=not copy
    )
    return update_status.Updates("known", checked=NOW, trouble=trouble, in_use=in_use)


def words(html):
    """What a reader sees of it."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def on_home(updates, saved, ready):
    """Home's Needs attention line, or None."""
    facts = update_notes.home_facts(updates, saved, True, ready)
    html = render_to_string(
        "stewardship/home.html",
        {
            "admin_chrome": {"admin": True},
            "suppress_admin_session_chrome": True,
            "dashboard": facts | {"installed": "1.61.0"},
        },
    )
    line = re.search(r"<li [^>]*data-home-update-trouble.*?</li>", html, re.S)
    return line and line[0]


def on_health(updates, saved, ready):
    """The notice in System health's Version and services, or None."""
    facts = update_notes.home_facts(updates, saved, True, ready)
    health = SimpleNamespace(settings_fault=facts["settings_fault"])
    html = render_to_string(
        "stewardship/system-health-panel-version.html", {"health": health}
    )
    notice = re.search(r"<div [^>]*data-health-update-settings.*?</div>", html, re.S)
    return notice and notice[0]


def on_updates(updates, saved, form):
    """The state line of Updates, with the settings ``form`` below it or not."""
    context = views.page_context(saved, updates, NOW, True, form)
    html = render_to_string("stewardship/updates-status.html", context)
    title = re.search(r'<h2 id="updates-state">(.*?)</h2>', html, re.S)[1]
    note = re.search(r'<p class="updates-note">(.*?)</p>', html, re.S)[1]
    return context["status"], f"{words(title)}. {words(note)}"


@pytest.mark.parametrize("copy", [True, False])
@pytest.mark.parametrize(
    ("saved", "ready", "title", "repairs", "ask_it"),
    [
        (DAMAGED, True, CANNOT, True, COMES_BACK),
        (MISSING, True, GONE, True, COMES_BACK),
        # The site can't write there.
        (DAMAGED, False, CANNOT, False, FOLDER),
        (MISSING, False, NOT_FOUND, False, FOLDER),
        (UNTRUSTED, False, CANNOT, False, FOLDER),
        # A save replaces neither.
        (NEWER, True, CANNOT, False, UPDATE_SITE),
        (GOOD, True, CANNOT, False, SEE_LOG),
    ],
)
def test_every_page_says_the_same(copy, saved, ready, title, repairs, ask_it):
    """What is so, then what an Administrator can do, then Ask IT."""
    updates = report(copy)
    effect = COPY if copy else BARRED
    looked = f"It last looked at {READ:%Y-%m-%dT%H:%M:%S+00:00} ."
    do = " Save good settings on Updates." if repairs else ""
    said = f"{title} {effect} {looked}{do} See Updates . Ask IT: {ask_it}"
    look = "warning" if copy else "danger"
    for page in (on_home, on_health):
        html = page(updates, saved, ready)
        assert words(html).endswith(said) and html.count(SEE_UPDATES) == 1
        assert f'class="notice notice-{look}"' in html
    form = ready and saved.state != update_policy.NEWER
    status, line = on_updates(updates, saved, form)
    here = " Save good settings below." if repairs else ""
    assert line.endswith(f"{title} {effect}{here} Ask IT: {ask_it}")
    assert status.level == ("warning" if copy else "error")


SAVED_SINCE = Found(update_policy.KNOWN, "new", SETTINGS, READ + timedelta(minutes=1))
FILE = update_status.InUse("file", SETTINGS, READ)
STARTS = update_status.InUse("default", SETTINGS, READ)


@pytest.mark.parametrize(
    ("updates", "saved"),
    [
        # A save on its way to the updater, whatever it went by before.
        (report(True), SAVED_SINCE),
        (report(False), SAVED_SINCE),
        # No updater, or a new one that has not run, or has and found nothing.
        *((update_status.Updates("missing"), file) for file in (MISSING, DAMAGED)),
        (update_status.Updates("known", checked=NOW), MISSING),
        (update_status.Updates("known", checked=NOW, in_use=STARTS), MISSING),
        # Put there by hand since then: moved, it keeps its older time.
        (update_status.Updates("known", checked=NOW, in_use=STARTS), GOOD),
        # It uses the file.
        (update_status.Updates("known", checked=NOW, in_use=FILE), GOOD),
    ],
)
def test_there_is_no_false_alarm(updates, saved):
    for ready in (True, False):
        assert on_home(updates, saved, ready) is None
        assert on_health(updates, saved, ready) is None
        status, _line = on_updates(updates, saved, ready)
        assert status.level != "error" and "update settings" not in status.title
        if saved in (GOOD, SAVED_SINCE) and updates.in_use.source != "file":
            assert status.title == "The server has not used the saved settings yet"


@pytest.mark.parametrize("copy", [True, False])
@pytest.mark.parametrize("saved", [DAMAGED, MISSING, UNTRUSTED, NEWER, GOOD])
def test_settings_that_cannot_be_used_never_read_as_updates_on(copy, saved):
    """Nor just after a save, while they have not been read."""
    for file in (saved, SAVED_SINCE):
        for form in (True, False):
            status, line = on_updates(report(copy), file, form)
            assert status.title not in {title for title, _ in views._MODES.values()}
            assert "updates are on" not in line


def test_a_graver_trouble_is_homes_one_line_and_the_others_keep_the_fault():
    """An update that did not finish comes first on Updates as well."""
    updates = report(False, update_status.Trouble("held"))
    assert "did not finish" in on_home(updates, DAMAGED, True)
    assert BARRED in words(on_health(updates, DAMAGED, True))
    assert "Updates have stopped" in on_updates(updates, DAMAGED, True)[1]
