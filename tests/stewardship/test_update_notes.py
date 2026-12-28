"""What Home and System health say of the update settings (#3214): which one
choice holds, and when settings that the updater cannot use are a fault, whose
words and remedies test_update_settings_fault.py has.
"""

from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_notes, update_policy
from parishkit.stewardship.update_notes import Choice, NewVersion
from parishkit.stewardship.update_policy import (
    DAMAGED,
    KNOWN,
    MISSING,
    NEWER,
    Found,
    Settings,
)
from parishkit.stewardship.update_status import Available, InUse, Trouble, Updates

READ = datetime(2054, 10, 2, 3, tzinfo=UTC)
CHECKED = READ - timedelta(hours=5)
NOTHING_SAVED = Found(MISSING, MISSING)
BROKEN = Found(DAMAGED, "mark")


def fault_of(report, file, ready=True):
    """The kind of the ``Fault`` there is, or None."""
    found = update_notes.settings_fault(report, file, ready)
    assert found is None or found.at == READ
    return found and found.kind


def settings(**changes):
    """The settings of a server that installs updates, with ``changes``."""
    values = {"check": True, "install": True, "cadence": "daily"}
    values |= {"start": "02:00", "end": "05:00", "time_zone": "America/New_York"}
    values |= {"deferral_days": 2, "campaign_hold": False}
    return Settings(**values | changes)


def updates(
    source="file", trouble=None, allowed=timedelta(days=3), barred=False, **changes
):
    """A report by an updater that goes by ``settings(**changes)``."""
    in_use = InUse(source, settings(**changes), READ, barred=barred)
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
        assert fault_of(Updates(state), BROKEN) is None
    assert fault_of(known, BROKEN) is None


COPY, BARRED = "settings_copy", "settings_barred"
BEFORE, AFTER = saved(READ - timedelta(days=1)), saved(READ + timedelta(minutes=1))


@pytest.mark.parametrize(
    ("source", "file", "found"),
    [
        # The updater used the file: what this process reads does not matter.
        *(("file", file, None) for file in (BEFORE, NOTHING_SAVED, BROKEN)),
        *(("last good copy", file, COPY) for file in (BEFORE, NOTHING_SAVED, BROKEN)),
        # Every server starts with no file: nothing is wrong.
        ("default", NOTHING_SAVED, None),
        # A good one moved there by hand since, which keeps its older time.
        ("default", BEFORE, None),
        *(("default", file, BARRED) for file in (BROKEN, Found(NEWER, "mark"))),
        # Saved since: the updater has not looked at it yet.
        *((source, AFTER, None) for source in ("last good copy", "default")),
    ],
)
def test_settings_the_updater_cannot_use_are_a_fault(source, file, found):
    """Its last good copy in use, or nothing installed for want of one (P-9)."""
    for ready in (True, False):
        assert fault_of(updates(source), file, ready) == found


def test_settings_that_are_gone_with_no_good_copy_are_a_fault_too():
    """#4058: the updater installs nothing then, but on a server where nobody ever
    saved any it says that its default starts updates (``InUse.barred``)."""
    assert fault_of(updates("default", barred=True), NOTHING_SAVED) == BARRED
    assert fault_of(updates("default", barred=True), AFTER) is None
    assert fault_of(updates("default", barred=True), BEFORE) == BARRED
    assert fault_of(updates("default"), NOTHING_SAVED) is None


@pytest.mark.parametrize("kind", ["held", "stale", "stopped", "put_off", "unanswered"])
def test_home_says_one_trouble_and_the_alerts_see_none_of_it(kind):
    """The settings' fault gives way to what stops updates now, but not to the
    mark of a failed update, which can stay for weeks."""
    report = updates("last good copy", Trouble(kind, READ), **HOLD)
    facts = update_notes.home_facts(report, BROKEN, False, True)
    chosen = Choice("held", READ)
    # System health and Updates still have it.
    assert facts.pop("settings_fault").kind == COPY
    assert facts == {"updates": report, "update_choice": chosen, "new_version": None}
    for trouble in (None, Trouble("failed", READ)):
        report = updates("last good copy", trouble)
        facts = update_notes.home_facts(report, BROKEN, True, True)
        found, fault = facts["updates"], facts["settings_fault"]
        assert found == report._replace(trouble=fault) and fault.kind == COPY
        assert found.troubles == ()
    failed = updates(trouble=Trouble("failed", READ))
    assert update_notes.home_facts(failed, BEFORE, True, True)["updates"] == failed


@pytest.mark.parametrize("kind", ["failed", "put_off", "unanswered"])
def test_settings_that_bar_every_update_are_not_hidden_by_a_lasting_mark(kind):
    """Those marks stay while nothing is tried, and what they promise of the next
    try would be false."""
    report = updates("default", Trouble(kind, READ))
    facts = update_notes.home_facts(report, BROKEN, True, True)
    assert facts["updates"].trouble.kind == BARRED
    # Nobody ever saved any: no fault, so the trouble stays.
    facts = update_notes.home_facts(report, NOTHING_SAVED, True, True)
    assert facts["updates"] == report


@pytest.mark.parametrize("kind", ["held", "stale", "stopped"])
def test_what_stops_everything_comes_before_settings_that_bar_updates(kind):
    """A person must settle it, or the next check replaces it."""
    report = updates("default", Trouble(kind, READ))
    assert update_notes.home_facts(report, BROKEN, True, True)["updates"] == report


def test_the_file_is_read_as_the_portal_reads_it(tmp_path):
    """No directory, as on a server without the mount, is no file."""
    assert update_policy.read(tmp_path / "none") == NOTHING_SAVED


FOUND, READY = READ - timedelta(days=3), READ + timedelta(days=1)
WAITS, YOUNG = Available("1.62.0", FOUND), Available("1.62.0", FOUND, READY)
NAMED = NewVersion("ready", "1.62.0", FOUND)
ONLY_FOUND = NAMED._replace(kind="found")
LATER = NewVersion("young", "1.62.0", READY)
CHECKS_OFF = {"allowed": None, "check": False}


def named(available, copies=True, trouble=None, file=BEFORE, **changes):
    """The ``new_version`` of Home, for a report of ``available``."""
    kind = trouble and Trouble(trouble, READ)
    report = updates(changes.pop("source", "file"), kind, **changes)
    report = report._replace(available=available)
    return update_notes.home_facts(report, file, copies, True)["new_version"]


@pytest.mark.parametrize(
    ("changes", "waits", "young"),
    [
        (OFF, NAMED, None),
        (HOLD, NAMED, None),
        (OFF | HOLD, NAMED, None),
        # Not known to be published still.
        (CHECKS_OFF, None, None),
        # The updater refuses a person's run too, whatever somebody chose.
        *(({"copies": False} | chosen, ONLY_FOUND, None) for chosen in ({}, OFF, HOLD)),
        # The server installs it by itself: nothing but until when it does not.
        ({}, None, LATER),
    ],
)
def test_a_version_is_named_while_nothing_installs_it(changes, waits, young):
    """#3214, P-21: beside the choice, and never against it."""
    assert named(None, **changes) is None
    assert named(WAITS, **changes) == waits
    assert named(YOUNG, **changes) == young


@pytest.mark.parametrize(
    ("trouble", "waits", "young"),
    [
        ("held", None, None),
        ("failed", NAMED, LATER),
        ("put_off", NAMED, None),
        # Withdrawn since, the very one refused, or refused as not known busy.
        *((kind, ONLY_FOUND, None) for kind in ("stale", "stopped", "unanswered")),
    ],
)
def test_no_version_is_named_against_a_trouble(trouble, waits, young):
    """An unfinished update must be settled first; and where updates should go
    in by themselves, the trouble alone says why they do not."""
    for changes in (OFF, HOLD):
        assert named(WAITS, trouble=trouble, **changes) == waits
    assert named(WAITS, trouble=trouble) is None
    assert named(YOUNG, trouble=trouble) == young


def test_settings_that_cannot_be_used_promise_no_time():
    """Nothing is installed at any time, or by which settings is not known."""
    for source in ("default", "last good copy"):
        assert named(YOUNG, source=source, file=BROKEN) is None
        assert named(WAITS, source=source, file=BROKEN) is None
    held = named(WAITS, source="last good copy", file=BROKEN, **HOLD)
    assert held == NAMED
