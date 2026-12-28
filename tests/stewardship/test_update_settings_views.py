"""What the Updates page says of the two files it compares (#3214): the saved
settings (``update_policy``) and what the updater last reported
(``update_status``)."""

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import update_notes, update_policy, update_status
from parishkit.stewardship.accounts import update_settings_views as views

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
SETTINGS = update_policy.Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)
WEEKLY = dataclasses.replace(SETTINGS, cadence="weekly", weekday="sunday")
SAVED = NOW - timedelta(days=3)
IN_USE = update_status.InUse(
    "file",
    SETTINGS,
    NOW - timedelta(minutes=5),
    NOW + timedelta(hours=18),
    NOW + timedelta(hours=21),
)
UPDATES = update_status.Updates("known", checked=NOW, updated=SAVED, done=True)
MISSING = update_policy.Found(update_policy.MISSING, "missing")


def found(settings=SETTINGS, saved_at=SAVED):
    """The file with ``settings`` in it."""
    return update_policy.Found(update_policy.KNOWN, "mark", settings, saved_at)


def said(file=None, in_use=IN_USE, offsite=True, **report):
    """The status of a file and a report."""
    report = UPDATES._replace(in_use=in_use, **report)
    return views.status(file or found(), report, NOW, offsite=offsite)


@pytest.mark.parametrize(
    ("changes", "mode"),
    [
        ({}, "on"),
        ({"install": False, "campaign_hold": True}, "reporting"),
        ({"campaign_hold": True}, "held"),
        ({"check": False, "campaign_hold": True}, "off"),
    ],
)
def test_the_state_line_says_what_the_settings_do(changes, mode):
    """No time is promised unless an update may start by itself."""
    settings = dataclasses.replace(SETTINGS, **changes)
    status = said(found(settings), IN_USE._replace(settings=settings))
    assert (status.title, status.level) == views._MODES[mode]
    assert status.note == views._MODE_NOTES[mode] and status.used == views.YES
    assert bool(status.next) == (mode != "on")


def test_updates_that_wait_for_off_site_copies_are_not_called_on():
    """#4014: the updater refuses every one until then, as Home says; but what
    somebody chose, or a trouble, is said first."""
    status = said(offsite=False)
    assert "wait for off-site" in status.title and status.level == "warning"
    assert "until off-site" in status.next and not status.offsite
    held = dataclasses.replace(SETTINGS, campaign_hold=True)
    status = said(found(held), IN_USE._replace(settings=held), offsite=False)
    assert status.title == views._MODES["held"][0] and status.offsite
    trouble = update_status.Trouble("stopped", NOW)
    status = said(offsite=False, trouble=trouble)
    assert "have a problem" in status.title and "until off-site" in status.next


DAMAGED = update_policy.Found(update_policy.DAMAGED, "a mark")
UNTRUSTED = update_policy.Found(update_policy.DAMAGED, update_policy.DAMAGED)
NEWER = update_policy.Found(update_policy.NEWER, "mark")
JUST_SAVED = found(saved_at=NOW - timedelta(minutes=2))
# What the last run used: these settings, others, or what it falls back on.
OTHERS = IN_USE._replace(settings=WEEKLY)
COPY = OTHERS._replace(source="last good copy")
DEFAULT = OTHERS._replace(source="default")
# Nothing there can be used, so it installs nothing (P-9).
NOTHING = DEFAULT._replace(opens=None, closes=None, barred=True)
LONG_AGO = NOW - timedelta(hours=5)
EARLIER = {"read_at": NOW - timedelta(minutes=9)}

STOPPED = ("Updates have stopped", "error", "until the problem is settled")
LATE = ("not looked at its update settings", "warning", "not known")
UNREADABLE = ("This page can’t read", "warning", "not known")
FOLDER = ("need attention", "error", "not known")
CANNOT_USE = "can’t use the saved update settings"
# On a page without the form, where the site can't look in the folder.
NOT_FOUND = "update settings can’t be read or found"
BARRED = (CANNOT_USE, "error", "put right")
NOT_USED = (CANNOT_USE, "warning", "not known")
# By the copy's own hours, which the updater gives.
BY_THE_COPY = (CANNOT_USE, "warning", "")
PROBLEM = ("Updates have a problem", "warning", "")
CANNOT_SHOW = ("can’t be shown", "unknown", "not known")
NOT_YET = ("has not used the saved settings yet", "info", "known once")
CANNOT_TELL = ("Can’t tell whether", "unknown", "not known")
ON = ("Automatic updates are on", "ok", "")


@pytest.mark.parametrize(
    ("file", "in_use", "trouble", "expected"),
    [
        # One cause at a time.
        (found(), IN_USE, None, ON),
        (JUST_SAVED, OTHERS, None, NOT_YET),
        (JUST_SAVED, COPY._replace(read_at=NOW - timedelta(minutes=9)), None, NOT_YET),
        (found(), COPY, None, NOT_USED),
        (found(), NOTHING, None, BARRED),
        # Moved there by hand since: it keeps its older time.
        (found(), DEFAULT, None, NOT_YET),
        (found(), None, None, CANNOT_TELL),
        (found(), None, "unreadable", CANNOT_TELL),
        (found(), IN_USE._replace(opens=None), None, (*ON[:2], "not known")),
        (MISSING, None, None, CANNOT_TELL),
        (MISSING, DEFAULT, None, ON),
        (MISSING, NOTHING, None, (NOT_FOUND, "error", "put right")),
        (MISSING, COPY, None, (NOT_FOUND, "warning", "")),
        (MISSING, IN_USE, None, UNREADABLE),
        (DAMAGED, None, None, CANNOT_TELL),
        (DAMAGED, DEFAULT, None, BARRED),
        (DAMAGED, COPY, None, BY_THE_COPY),
        (DAMAGED, IN_USE, None, UNREADABLE),
        (UNTRUSTED, IN_USE, None, UNREADABLE),
        (UNTRUSTED, COPY, None, BY_THE_COPY),
        (UNTRUSTED, DEFAULT, None, BARRED),
        (UNTRUSTED, None, None, FOLDER),
        (NEWER, COPY, None, BY_THE_COPY),
        (NEWER, IN_USE, None, CANNOT_SHOW),
        (NEWER, None, None, CANNOT_SHOW),
        (NEWER, DEFAULT, None, BARRED),
        # The default is what the file says, yet it could not be taken.
        (found(), IN_USE._replace(source="default", barred=True), None, BARRED),
        # So with the copy, though it says the same as the file.
        (found(), IN_USE._replace(source="last good copy"), None, NOT_USED),
        # Saved a moment ago: never "on" before the updater took the file itself.
        (JUST_SAVED, NOTHING, None, NOT_YET),
        (JUST_SAVED, IN_USE._replace(source="default", **EARLIER), None, NOT_YET),
        (
            JUST_SAVED,
            IN_USE._replace(source="last good copy", **EARLIER),
            None,
            NOT_YET,
        ),
        # An old read says nothing of now, whatever it used.
        (found(), IN_USE._replace(read_at=LONG_AGO), None, LATE),
        (JUST_SAVED, OTHERS._replace(read_at=LONG_AGO), None, LATE),
        (MISSING, DEFAULT._replace(read_at=LONG_AGO), None, LATE),
        # Several at once: an update held for a person, then the settings, then a
        # late run, then any other trouble, then the rest.
        (found(), IN_USE._replace(read_at=LONG_AGO), "held", STOPPED),
        (found(), COPY, "held", STOPPED),
        (UNTRUSTED, COPY, "held", STOPPED),
        (MISSING, None, "held", STOPPED),
        # Only where a save here would end it does the fault come before that.
        (UNTRUSTED, COPY._replace(read_at=LONG_AGO), "failed", LATE),
        (found(), COPY._replace(read_at=LONG_AGO), None, LATE),
        (DAMAGED, IN_USE._replace(read_at=LONG_AGO), None, LATE),
        (UNTRUSTED, DEFAULT, "failed", BARRED),
        (DAMAGED, DEFAULT, "failed", BARRED),
        (found(), COPY, "failed", NOT_USED),
        (found(), IN_USE, "failed", PROBLEM),
        (JUST_SAVED, OTHERS, "stopped", (*PROBLEM[:2], "not known")),
        (NEWER, IN_USE, "failed", PROBLEM),
        (MISSING, None, "failed", (*PROBLEM[:2], "not known")),
    ],
)
def test_the_first_of_several_things_is_said(file, in_use, trouble, expected):
    """The one order of precedence (``views.status``): title, icon and next start."""
    status = said(file, in_use, trouble=trouble and update_status.Trouble(trouble))
    title, level, ahead = expected
    assert title in status.title and status.level == level
    assert ahead in status.next and bool(status.next) == bool(ahead)


@pytest.mark.parametrize(
    ("file", "in_use", "repairs"),
    [
        *((DAMAGED, in_use, True) for in_use in (DEFAULT, COPY, IN_USE, None)),
        *((MISSING, in_use, True) for in_use in (NOTHING, COPY, IN_USE)),
        # A save here would not help.
        *((file, NOTHING, False) for file in (found(), NEWER, UNTRUSTED)),
    ],
)
def test_damaged_settings_are_put_right_in_the_form_where_there_is_one(
    file, in_use, repairs
):
    """#4058: only what is left after that is for the IT person."""
    updates = UPDATES._replace(in_use=in_use)
    status = views.status(file, updates, NOW, True)
    assert status.do == (update_notes.SAVE_HERE if repairs else "")
    assert status.ask_it or in_use in (IN_USE, None)
    plain = views.status(file, updates, NOW)
    assert not plain.do and plain.ask_it
    assert file is MISSING or status.title == plain.title
    assert status.next == plain.next


def test_a_fault_that_a_save_ends_comes_before_a_late_run():
    """#4058: once saved, the page says that the updater has not looked."""
    late = UPDATES._replace(in_use=NOTHING._replace(read_at=LONG_AGO))
    assert "update settings are gone" in views.status(MISSING, late, NOW, True).title
    assert LATE[0] in views.status(MISSING, late, NOW).title
    assert LATE[0] in views.status(JUST_SAVED, late, NOW, True).title


def test_a_server_without_updates_is_said_before_anything_else():
    for file in (found(), MISSING, UNTRUSTED):
        status = views.status(file, update_status.Updates("missing"), NOW)
        assert "not set up" in status.title and status.next == "none"


@pytest.mark.parametrize("changes", [{"check": False}, {"campaign_hold": True}, {}])
def test_no_title_states_settings_that_the_server_does_not_go_by(changes):
    """Neither the ones just saved nor the ones before."""
    settings = dataclasses.replace(SETTINGS, deferral_days=9, **changes)
    titles = {str(title) for title, _level in views._MODES.values()}
    file = found(settings, NOW - timedelta(minutes=2))
    for in_use in (OTHERS, None, IN_USE._replace(read_at=LONG_AGO)):
        assert str(said(file, in_use).title) not in titles
    held = IN_USE._replace(settings=settings)
    assert str(said(file, held).title) in titles


def test_a_zones_old_name_is_the_same_zone():
    """As a save would tidy it."""
    older = dataclasses.replace(SETTINGS, time_zone="US/Eastern")
    assert said(in_use=IN_USE._replace(settings=older)).used == views.YES


def test_without_saved_settings_the_note_says_whose_the_server_uses():
    assert "Nobody has saved" in said(MISSING, DEFAULT).note
    assert "Nobody has saved" in said(MISSING, None).note
    assert "are damaged" in said(DAMAGED, None).note


def draw(file, updates, offsite=True):
    """The page's status fragment and its settings."""
    context = views.page_context(file, updates, NOW, offsite)
    return render_to_string("stewardship/updates-status.html", context), context


def test_every_state_draws_the_same_facts_and_announces_only_its_state_line():
    """So a new report moves nothing (UI-R-011) and a time read again is not
    read out (UI-R-012)."""
    reports = [
        UPDATES._replace(in_use=IN_USE),
        UPDATES._replace(allowed=None, updated=None),
        update_status.Updates("missing"),
        update_status.Updates("unreadable"),
        update_status.Updates("newer", "2.0.0"),
    ]
    for file in (found(), MISSING, UNTRUSTED):
        for report in reports:
            text, context = draw(file, report)
            facts = text.partition('id="updates-settings"')[0]
            assert facts.count("<dt>") == 7 and "None" not in text
            status = context["status"]
            words = f"{status.title}. {status.note}"
            if status.ask_it:
                words += f" Ask IT: {status.ask_it}"
            assert f'data-live-announce="{words}"' in text
            assert 'data-live-interval="30000" data-live-pending' in text


def test_the_version_that_waits_is_named_as_home_names_it():
    """By the one rule for every page (#3214, P-21), in its row's words."""
    by_hand = dataclasses.replace(SETTINGS, install=False)
    waits = UPDATES._replace(
        in_use=IN_USE._replace(settings=by_hand),
        available=update_status.Available("1.62.0", SAVED, None),
    )
    for offsite, words in ((True, "1.62.0 is ready to install"), (False, "1.62.0 (")):
        text, context = draw(found(by_hand), waits, offsite)
        home = update_notes.home_facts(waits, found(by_hand), offsite, True)
        assert context["new_version"] == home["new_version"]
        assert f"<dt>New version</dt><dd>{words}" in text.replace("\n", "")
    # The server installs it by itself, or there is none.
    for report in (waits._replace(in_use=IN_USE), UPDATES._replace(in_use=IN_USE)):
        assert "<dt>New version</dt><dd>none to show" in draw(found(), report)[0]
    missing = update_status.Updates("missing")
    assert "<dt>New version</dt><dd>not known" in draw(MISSING, missing)[0]


def test_updates_that_wait_for_off_site_copies_link_their_page():
    updates = UPDATES._replace(in_use=IN_USE)
    link = 'href="/admin/system/integrations/backup/"'
    assert link in draw(found(), updates, False)[0]
    assert link not in draw(found(), updates)[0]


def test_the_settings_are_shown_in_words_with_the_zone_they_were_saved_in():
    _, context = draw(found(WEEKLY), UPDATES)
    facts = {str(label): str(value) for label, value in context["facts"].items()}
    assert facts["How often"] == "once a week, on Sunday"
    assert facts["Start between"].endswith("America/New_York")
    whole = dataclasses.replace(SETTINGS, end=SETTINGS.start)
    _, context = draw(found(whole), UPDATES)
    assert "any time of day, America/New_York" in context["facts"].values()
    assert draw(MISSING, UPDATES)[1]["facts"] is None


def test_the_readers_own_hours_stand_beside_the_saved_ones():
    """Their next moments; none for the whole day, which is no other in any zone."""
    pacific = dataclasses.replace(WEEKLY, time_zone="US/Pacific")
    text, context = draw(found(pacific), UPDATES)
    assert context["hours"] == {
        "opens": datetime(2054, 10, 4, 9, tzinfo=UTC),
        "closes": datetime(2054, 10, 4, 12, tzinfo=UTC),
        "zone": "America/Los_Angeles",
    }
    assert text.count("data-other-zone-time data-clock") == 2
    whole = dataclasses.replace(SETTINGS, end=SETTINGS.start)
    assert "data-other-zone-time" not in draw(found(whole), UPDATES)[0]


def test_a_default_that_installs_nothing_is_not_listed_as_used():
    """Beside "Nothing is installed", its "Install updates: on" would be false."""
    default = UPDATES._replace(in_use=DEFAULT)
    assert "updates-settings" not in draw(DAMAGED, default)[0]
    assert "updates-settings" in draw(MISSING, default)[0]
    gone = UPDATES._replace(in_use=NOTHING)
    assert "updates-settings" not in draw(MISSING, gone)[0]


def test_why_there_is_no_form_is_said_once():
    """By the state line, unless it says nothing of it."""
    for file, in_use, kept in (
        (DAMAGED, NOTHING, ""),
        (UNTRUSTED, None, ""),
        (NEWER, None, ""),
        (found(), IN_USE, "why"),
        (found(), DEFAULT, "why"),
        (MISSING, DEFAULT, "why"),
    ):
        context = draw(file, UPDATES._replace(in_use=in_use))[1] | {"no_form": "why"}
        assert views.said_once(context)["no_form"] == kept


def test_settings_never_saved_and_settings_lost_are_told_apart():
    assert "none yet" in draw(MISSING, UPDATES._replace(in_use=DEFAULT))[0]
    assert "none that can be used" in draw(DAMAGED, UPDATES)[0]
    held = update_status.Trouble("held")
    for in_use in (NOTHING, COPY, IN_USE):
        for trouble in (None, held):
            gone = UPDATES._replace(in_use=in_use, trouble=trouble)
            text, context = draw(MISSING, gone)
            assert "none that can be used" in text and context["no_file"]
