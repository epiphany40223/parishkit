"""Which settings the updater can't use, and which of them a save puts right (#4058).

The same file goes to the updater's own reader and to the portal's, and the updater's
answer comes back as its status file has it, so the words of ``update_notes.Fault``
rest on what both programs really do."""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from hosttools.fakeproduct import FILES, installed
from hosttools.test_policy import NULL, content

from parishkit.hosttools import policy
from parishkit.stewardship import (
    runtime_paths,
    update_notes,
    update_policy,
    update_status,
)

PORTAL = runtime_paths.APPLICATION_UID
PLACE = policy.place("stewardship", owners=(0, PORTAL), campaigns=True)
FOLDER = PLACE.path.parent
TIME = "%Y-%m-%dT%H:%M:%SZ"


def looks(
    data, copy, tmp_path, *, now, mode=0o644, folder=0o755, above=0o755, plant=None
):
    """What a run of the updater at ``now`` finds, by the file's ``data`` and its
    ``copy`` (None for none), and what the portal reads of its status file."""
    machine = installed()
    machine.plant_dir(FOLDER.parent, mode=above)
    machine.plant_dir(FOLDER, mode=folder, uid=PORTAL)
    if plant:
        plant(machine)
    elif data is not None:
        machine.plant(PLACE.path, data, mode=mode, uid=PORTAL)
    if copy is not None:
        machine.plant(FILES.policy, copy)
    loaded = policy.read(machine.durable(), PLACE, FILES, "America/New_York")
    turn = policy.opening(loaded, now.timestamp())
    time = now.strftime(TIME)
    # As ``engine.Update.policy_used`` writes it.
    report = {
        "format": 1,
        "held_for_person": False,
        "last_check": {"time": time, "result": "nothing"},
        "last_successful_check": {"time": time},
        "policy": {
            "source": loaded.source,
            "said": loaded.said,
            "settings": policy.settings(loaded, PLACE),
            "read_at": time,
            "next": turn
            and {"opens": f"{turn.opens:{TIME}}", "closes": f"{turn.closes:{TIME}}"},
        },
    }
    path = tmp_path / "update-status.json"
    path.write_text(json.dumps(report))
    found = update_status.read(now, path)
    assert found.in_use is not None
    return loaded, found


def write(place, data, mode=0o644):
    """The portal's view of the same file."""
    (place / update_policy.NAME).write_bytes(data)
    (place / update_policy.NAME).chmod(mode)


@pytest.fixture
def place(tmp_path):
    """The settings' folder, empty."""
    path = tmp_path / "policy"
    path.mkdir(mode=0o755)
    return path


def link(place):
    """A link in the file's place, to a good file."""
    write(place, content())
    os.rename(place / update_policy.NAME, place / "elsewhere")
    (place / update_policy.NAME).symlink_to(place / "elsewhere")


BROKEN = b"{ not JSON"
COPIES = [
    # The updater's copy, and what it does without the file.
    (content(), "settings_copy"),
    (None, "settings_barred"),
    (BROKEN, "settings_barred"),
]
# Each fault of the file itself, for the updater and for the portal.
FAULTS = {
    "damaged": (BROKEN, {}, lambda place: write(place, BROKEN)),
    "empty": (b"", {}, lambda place: write(place, b"")),
    "a field": (
        content(check=NULL),
        {},
        lambda place: write(place, content(check=NULL)),
    ),
    "too large": (
        content(filler="x" * policy.LIMIT),
        {},
        lambda place: write(place, content(filler="x" * policy.LIMIT)),
    ),
    "rights": (
        content(),
        {"mode": 0o666},
        lambda place: write(place, content(), 0o666),
    ),
    "a link": (
        None,
        {"plant": lambda machine: machine.plant_link(PLACE.path, "elsewhere")},
        link,
    ),
}


@pytest.mark.parametrize(("copy", "kind"), COPIES)
@pytest.mark.parametrize("name", FAULTS)
def test_a_save_puts_right_whatever_is_wrong_with_the_file(
    tmp_path, place, name, copy, kind
):
    """The updater refuses it, every page says so, and it takes the saved one."""
    data, how, plant = FAULTS[name]
    now = datetime.now(UTC) - timedelta(hours=2)
    loaded, updates = looks(data, copy, tmp_path, now=now, **how)
    assert loaded.damaged
    assert (loaded.barred is not None) == (kind == "settings_barred")
    plant(place)
    _repaired(place, tmp_path, updates, copy, kind, update_policy.DAMAGED)


@pytest.mark.parametrize(("copy", "kind"), COPIES)
def test_a_save_puts_back_settings_that_are_gone(tmp_path, place, copy, kind):
    """But a server that never had any is as it should be."""
    now = datetime.now(UTC) - timedelta(hours=2)
    loaded, updates = looks(None, copy, tmp_path, now=now)
    if copy is None:
        assert loaded.barred is None
        found = update_policy.read(place)
        assert update_notes.settings_fault(updates, found, True) is None
        return
    _repaired(place, tmp_path, updates, copy, kind, update_policy.MISSING)


def _repaired(place, tmp_path, updates, copy, kind, state):
    """The fault is said with a save as its remedy; and a save ends it, both at
    once, while the updater has not looked, and when it has."""
    found = update_policy.read(place)
    fault = update_notes.settings_fault(updates, found, update_policy.writable(place))
    assert (found.state, fault.kind) == (state, kind)
    assert fault.do == update_notes.SAVE_THERE
    good = update_policy.settings_of(json.loads(content()))
    with update_policy.editing(place) as edit:
        edit.replace(good)
    found = update_policy.read(place)
    assert update_notes.settings_fault(updates, found, True) is None
    saved = (place / update_policy.NAME).read_bytes()
    later = datetime.now(UTC) + timedelta(minutes=15)
    loaded, updates = looks(saved, copy, tmp_path, now=later)
    assert (loaded.source, loaded.barred) == (policy.FILE, None)
    assert update_notes.settings_fault(updates, found, True) is None


@pytest.mark.parametrize(("copy", "kind"), COPIES)
def test_what_no_save_can_put_right_is_for_the_it_person(tmp_path, place, copy, kind):
    """The folder's rights, a folder in the file's place, a newer release's form,
    and what this site can't see: here the folder above."""
    now = datetime.now(UTC) - timedelta(hours=2)
    name = place / update_policy.NAME

    def said(data=None, **how):
        """The fault of what the updater and the portal find now."""
        loaded, updates = looks(data, copy, tmp_path, now=now, **how)
        assert loaded.damaged
        found, ready = update_policy.read(place), update_policy.writable(place)
        fault = update_notes.settings_fault(updates, found, ready)
        assert (fault.kind, fault.do) == (kind, "")
        good = update_policy.settings_of(json.loads(content()))
        refused = pytest.raises(update_policy.CannotSave)
        with refused, update_policy.editing(place) as edit:
            edit.replace(good)
        return fault.ask_it

    newer = content(format=2)
    write(place, newer)
    assert said(newer) == update_notes.NEWER
    name.unlink()
    name.mkdir()
    (name / "inside").touch()
    planted = {"plant": lambda machine: machine.plant_dir(PLACE.path, uid=PORTAL)}
    assert said(**planted) == update_notes.FOLDER
    (name / "inside").unlink()
    name.rmdir()
    write(place, content())
    place.chmod(0o777)
    assert said(content(), folder=0o777) == update_notes.FOLDER
    place.chmod(0o755)

    # The site reads a good file, saved before the updater looked and refused it.
    before = (now - timedelta(days=1)).timestamp()
    os.utime(name, (before, before))

    loaded, updates = looks(content(), copy, tmp_path, now=now, above=0o777)
    assert loaded.damaged
    fault = update_notes.settings_fault(updates, update_policy.read(place), True)
    assert (fault.kind, fault.do, fault.ask_it) == (kind, "", update_notes.SEE_LOG)
