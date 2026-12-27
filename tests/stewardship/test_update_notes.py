"""What Home and System health say of the update settings (#3214): which one
choice holds, and when settings that the updater cannot use are a fault.
"""

from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_notes, update_policy
from parishkit.stewardship.update_notes import Choice
from parishkit.stewardship.update_policy import (
    DAMAGED,
    KNOWN,
    MISSING,
    NEWER,
    Found,
    Settings,
)
from parishkit.stewardship.update_status import InUse, Trouble, Updates

READ = datetime(2054, 10, 2, 3, tzinfo=UTC)
CHECKED = READ - timedelta(hours=5)
NOTHING_SAVED = Found(MISSING, MISSING)
BROKEN = Found(DAMAGED, DAMAGED)


def settings(**changes):
    """The settings of a server that installs updates, with ``changes``."""
    values = {"check": True, "install": True, "cadence": "daily"}
    values |= {"start": "02:00", "end": "05:00", "time_zone": "America/New_York"}
    values |= {"deferral_days": 2, "campaign_hold": False}
    return Settings(**values | changes)


def updates(source="file", trouble=None, allowed=timedelta(days=3), **changes):
    """A report by an updater that goes by ``settings(**changes)``."""
    in_use = InUse(source, settings(**changes), READ)
    return Updates("known", None, CHECKED, None, False, trouble)._replace(
        allowed=allowed, in_use=in_use
    )


def saved(at):
    """A good file saved ``at`` that time."""
    return Found(KNOWN, "mark", settings(), at)


OFF = {"install": False}
HOLD = {"campaign_hold": True}


@pytest.mark.parametrize(
    ("changes", "found"),
    [
        ({}, None),
        (HOLD, Choice("held", READ)),
        (OFF, Choice("reporting", READ)),
        # Ending the hold would install nothing.
        (OFF | HOLD, Choice("reporting", READ)),
        # Checks off: nothing is there to install or to hold.
        ({"allowed": None, "check": False} | OFF | HOLD, Choice("off", CHECKED)),
        # The two fields disagree, so neither is believed.
        ({"check": False} | HOLD, None),
    ],
)
def test_one_choice_is_said_the_one_that_stops_the_most(changes, found):
    """Never two that contradict one another, and never "on"."""
    assert update_notes.choice(updates(**changes), True) == found
    # Off-site copies not set up say something only where nobody chose it.
    waits = found if changes else Choice("offsite", READ)
    assert update_notes.choice(updates(**changes), False) == waits


def test_an_updater_that_reports_no_settings_gives_no_choice():
    """An updater before #3214 tells only that checks are off."""
    known = updates(**HOLD)._replace(in_use=None)
    off = known._replace(allowed=None)
    for copies in (True, False):
        assert update_notes.choice(known, copies) is None
        assert update_notes.choice(off, copies) == Choice("off", CHECKED)
    for state in ("missing", "unreadable", "newer"):
        assert update_notes.choice(Updates(state), False) is None
        assert update_notes.unused(Updates(state), BROKEN) is None
    assert update_notes.unused(known, BROKEN) is None


COPY = Trouble("settings_copy", READ)
BARRED = Trouble("settings_barred", READ)
BEFORE, AFTER = saved(READ - timedelta(days=1)), saved(READ + timedelta(minutes=1))


@pytest.mark.parametrize(
    ("source", "file", "found"),
    [
        # The updater used the file: what this process reads does not matter.
        *(("file", file, None) for file in (BEFORE, NOTHING_SAVED, BROKEN)),
        *(("last good copy", file, COPY) for file in (BEFORE, NOTHING_SAVED, BROKEN)),
        # Every server starts with no file: nothing is wrong.
        ("default", NOTHING_SAVED, None),
        *(("default", file, BARRED) for file in (BEFORE, BROKEN, Found(NEWER, "mark"))),
        # Saved since: the updater has not looked at it yet.
        *((source, AFTER, None) for source in ("last good copy", "default")),
    ],
)
def test_settings_the_updater_cannot_use_are_a_fault(source, file, found):
    """Its last good copy in use, or nothing installed for want of one (P-9)."""
    assert update_notes.unused(updates(source), file) == found


@pytest.mark.parametrize("kind", ["held", "stale", "stopped", "put_off", "unanswered"])
def test_home_says_one_trouble_and_the_alerts_see_none_of_it(kind):
    """The settings' fault gives way to what stops updates now, but not to the
    mark of a failed update, which can stay for weeks."""
    report = updates("last good copy", Trouble(kind, READ), **HOLD)
    facts = update_notes.home_facts(report, BROKEN, False)
    assert facts == {"updates": report, "update_choice": Choice("held", READ)}
    for trouble in (None, Trouble("failed", READ)):
        report = updates("last good copy", trouble)
        found = update_notes.home_facts(report, BROKEN, True)["updates"]
        assert found == report._replace(trouble=COPY)
        assert found.troubles == ()
    failed = updates(trouble=Trouble("failed", READ))
    assert update_notes.home_facts(failed, BEFORE, True)["updates"] == failed


@pytest.mark.parametrize("kind", ["failed", "put_off", "unanswered"])
def test_settings_that_bar_every_update_are_not_hidden_by_a_lasting_mark(kind):
    """Those marks stay while nothing is tried, and what they promise of the next
    try would be false."""
    report = updates("default", Trouble(kind, READ))
    facts = update_notes.home_facts(report, BROKEN, True)
    assert facts["updates"].trouble == BARRED
    # Nobody ever saved any: no fault, so the trouble stays.
    facts = update_notes.home_facts(report, NOTHING_SAVED, True)
    assert facts["updates"] == report


@pytest.mark.parametrize("kind", ["held", "stale", "stopped"])
def test_what_stops_everything_comes_before_settings_that_bar_updates(kind):
    """A person must settle it, or the next check replaces it."""
    report = updates("default", Trouble(kind, READ))
    assert update_notes.home_facts(report, BROKEN, True)["updates"] == report


def test_the_file_is_read_as_the_portal_reads_it(tmp_path):
    """No directory, as on a server without the mount, is no file."""
    assert update_policy.read(tmp_path / "none") == NOTHING_SAVED
