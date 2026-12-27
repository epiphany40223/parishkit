"""The portal's reading and writing of the update settings' file (#3214).

Each way that a save can end has a test here: stopped by the server at any step,
killed at any step, overtaken by another save or by hand. The form itself is
compared with the updater's in ``host/test_policy_form.py``, and the audit event
beside the file is in ``database/test_update_settings_postgresql.py``.
"""

import dataclasses
import errno
import json
import os
import re
import stat
import threading
from datetime import UTC, datetime
from itertools import product
from pathlib import Path

import pytest

from parishkit.stewardship import update_policy
from parishkit.stewardship.audit.log_rows import DETAIL_LIMIT
from parishkit.stewardship.schema_primitives import canonical_timezone, timezone_names
from parishkit.stewardship.update_policy import (
    DAMAGED,
    KNOWN,
    MISSING,
    NEW,
    NEWER,
    OLD,
    CannotSave,
    FileChanged,
    InvalidSettings,
    SaveBusy,
    Settings,
    editing,
    read,
)

FIRST = Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)
SECOND = dataclasses.replace(FIRST, cadence="weekly", weekday="sunday", install=False)


@pytest.fixture
def place(tmp_path, monkeypatch):
    """The settings' directory, empty; its file is ``update_policy.NAME``."""
    path = tmp_path / "policy"
    path.mkdir(mode=0o755)
    monkeypatch.setattr(update_policy, "DIRECTORY", path)
    monkeypatch.setattr(update_policy, "WAIT", 0.1)
    return path


def plant(place, content, mode=0o644):
    """Write the file as a person does."""
    if isinstance(content, Settings):
        content = content.fields()
    if not isinstance(content, bytes):
        content = json.dumps(content).encode()
    file = place / update_policy.NAME
    file.write_bytes(content)
    file.chmod(mode)
    return content


def save(settings):
    """A save in which nothing fails."""
    with editing() as edit:
        edit.replace(settings)


def names(place):
    """What is in the directory."""
    return sorted(each.name for each in place.iterdir())


def test_a_save_writes_the_whole_file_and_leaves_nothing_beside_it(place):
    assert read() == update_policy.Found(MISSING, MISSING)
    before = datetime.now(UTC).replace(microsecond=0)
    umask = os.umask(0o077)
    try:
        save(FIRST)
        save(SECOND)
    finally:
        os.umask(umask)
    assert names(place) == [update_policy.NAME]
    file = place / update_policy.NAME
    assert stat.S_IMODE(file.stat().st_mode) == 0o644
    assert json.loads(file.read_bytes()) == {
        "format": 1,
        "check": True,
        "install": False,
        "cadence": "weekly",
        "weekday": "sunday",
        "deferral_days": 2,
        "campaign_hold": False,
        "window": {"start": "02:00", "end": "05:00", "time_zone": "America/New_York"},
    }
    found = read()
    assert (found.state, found.settings) == (KNOWN, SECOND)
    assert before <= found.saved_at <= datetime.now(UTC)


def test_what_is_wrong_with_the_file_is_an_answer(place):
    def state(content=None, **options):
        """What ``read`` says of such a file."""
        plant(place, FIRST if content is None else content, **options)
        found = read()
        assert (found.settings is None) == (found.state != KNOWN)
        return found.state

    file = place / update_policy.NAME
    assert state() == KNOWN
    assert state(mode=0o664) == state(mode=0o646) == DAMAGED
    file.chmod(0o644)
    os.link(file, place / "other")
    assert read().state == DAMAGED
    (place / "other").unlink()
    good = json.dumps(FIRST.fields()).encode()
    assert state(good + b" " * (update_policy.LIMIT - len(good))) == KNOWN
    assert state(good + b" " * (update_policy.LIMIT + 1 - len(good))) == DAMAGED
    assert state(b"") == state(good[:-3]) == state(b"\xff") == state(b"[]") == DAMAGED
    assert state(b"[" * update_policy.LIMIT) == DAMAGED
    assert state(FIRST.fields() | {"format": 2}) == NEWER
    assert state({"format": 0}) == NEWER
    assert state(FIRST.fields() | {"format": True}) == DAMAGED
    file.unlink()
    os.mkfifo(file)
    assert read().state == DAMAGED
    file.unlink()
    file.symlink_to("other")
    assert read().state == DAMAGED
    file.unlink()
    place.rmdir()
    assert read().state == MISSING
    assert not update_policy.writable()


@pytest.mark.skipif(os.geteuid() == 0, reason="root may do all of it")
def test_a_file_or_directory_closed_to_the_portal(place):
    """A file by hand with 0600 of root's cannot be read, but can be replaced;
    a directory of root's lets nothing be written, and says so before a save."""
    plant(place, SECOND, mode=0)
    assert read().state == DAMAGED
    assert update_policy.writable()
    save(FIRST)
    assert read().settings == FIRST
    place.chmod(0o555)
    try:
        assert not update_policy.writable()
        with pytest.raises(CannotSave):
            save(SECOND)
    finally:
        place.chmod(0o755)
    assert (read().settings, names(place)) == (FIRST, [update_policy.NAME])


def test_a_save_without_the_directory_is_refused(place):
    place.rmdir()
    with pytest.raises(CannotSave):
        save(FIRST)
    place.symlink_to(place.parent)
    assert read().state == DAMAGED
    with pytest.raises(CannotSave):
        save(FIRST)


def test_a_save_keeps_the_fields_it_does_not_know(place):
    fields = SECOND.fields() | {"added": {"later": [1]}, "start": "x"}
    fields["window"] = fields["window"] | {"note": "\ud800"}
    plant(place, fields)
    save(FIRST)
    kept = json.loads((place / update_policy.NAME).read_bytes())
    assert kept["added"] == {"later": [1]} and kept["start"] == "x"
    assert kept["window"] == FIRST.fields()["window"] | {"note": "\ud800"}
    assert (kept["weekday"], read().settings) == (None, FIRST)


def test_a_file_that_would_grow_too_large_stays_as_it_is(place):
    fields = FIRST.fields() | {"added": ["x"] * 700}
    before = plant(place, fields)
    assert read().state == KNOWN
    with pytest.raises(CannotSave) as refused:
        save(SECOND)
    assert refused.value.reason == update_policy.TOO_LARGE
    assert (place / update_policy.NAME).read_bytes() == before
    assert names(place) == [update_policy.NAME]


@pytest.mark.parametrize("kind", ["another format", "a directory"])
def test_what_a_save_never_replaces(place, kind):
    file = place / update_policy.NAME
    if kind == "a directory":
        file.mkdir()
    else:
        plant(place, {"format": 2, "check": False})
    with pytest.raises(CannotSave) as refused:
        save(FIRST)
    reason = "not_ready" if file.is_dir() else "newer_format"
    assert refused.value.reason == reason
    assert file.is_dir() or json.loads(file.read_bytes())["format"] == 2
    assert names(place) == [update_policy.NAME]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("check", 1),
        ("cadence", "monthly"),
        ("deferral_days", 31),
        ("start", "2:00"),
        ("end", "02:30"),
        ("time_zone", "America/Nowhere"),
        ("time_zone", ["UTC"]),
    ],
)
def test_wrong_settings_are_refused_by_name_before_anything_is_written(
    place, field, value
):
    with pytest.raises(InvalidSettings) as refused:
        save(dataclasses.replace(FIRST, **{field: value}))
    assert refused.value.field == ("window" if value == "02:30" else field)
    with pytest.raises(InvalidSettings, match="weekday"):
        save(dataclasses.replace(FIRST, cadence="weekly"))
    assert names(place) == []


def test_a_save_writes_a_zones_present_name_and_a_day_only_when_weekly(place):
    save(dataclasses.replace(FIRST, time_zone="US/Eastern", weekday="monday"))
    assert read().settings == FIRST


STATES = ("missing", "known", "damaged")


def start(place, state):
    """Put the file in ``state``, with what a killed save left beside it."""
    for name in (NEW, OLD):
        (place / name).write_bytes(b"half a fi")
    if state == "known":
        plant(place, SECOND)
    elif state == "damaged":
        plant(place, b'{"format": 1', mode=0o600)


def held(place):
    """The file's bytes, or None."""
    file = place / update_policy.NAME
    return file.read_bytes() if file.exists() else None


class Killed(BaseException):
    """Ends the process: nothing it would still do happens."""


class Steps:
    """``os`` for the module, which fails at its ``at``-th call that touches the
    disk: once with ``error``, or for good if ``error`` is ``Killed``."""

    TOUCHING = ("open", "stat", "fchmod", "fsync", "rename", "unlink")

    def __init__(self, at, error):
        self.at, self.error, self.count = at, error, 0

    def __getattr__(self, name):
        real = getattr(os, name)
        if name not in self.TOUCHING:
            return real

        def step(*args, **options):
            """The real call, unless it is the one that fails."""
            self.count += 1
            if self.count == self.at or (self.count > self.at and self.dead):
                raise self.error
            return real(*args, **options)

        return step

    @property
    def dead(self):
        """Whether nothing runs after the failure."""
        return isinstance(self.error, Killed)


def stopped(monkeypatch, at, error):
    """Save ``FIRST`` with a failure at step ``at``: whether it was refused, or
    None when it has no such step."""
    steps = Steps(at, error)
    monkeypatch.setattr(update_policy, "os", steps)
    refused = False
    try:
        save(FIRST)
    except (CannotSave, FileChanged, Killed):
        refused = True
    finally:
        monkeypatch.setattr(update_policy, "os", os)
    return refused if steps.count >= at else None


@pytest.mark.parametrize("state", STATES)
def test_a_save_killed_at_any_step_leaves_a_whole_file(place, monkeypatch, state):
    """The old one or the new one; no file only where the old one could not be
    used. The next save works, and removes what was left."""
    ends = set()
    for at in range(1, 100):
        for name in names(place):
            (place / name).unlink()
        start(place, state)
        old = held(place)
        if stopped(monkeypatch, at, Killed()) is None:
            break
        content = held(place)
        assert content in (old, None) or read().settings == FIRST
        ends.add("old" if content == old else "none" if content is None else "new")
        save(FIRST)
        assert (names(place), read().settings) == ([update_policy.NAME], FIRST)
    assert at > 10
    assert ends == {"old", "new"} | ({"none"} if state == "damaged" else set())


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("number", [errno.ENOSPC, errno.EROFS, errno.EIO])
def test_a_step_the_server_refuses_leaves_the_file_as_it_was(
    place, monkeypatch, state, number
):
    """A full disk, a read-only one, one that fails: refused, with the old bytes
    at the name; or saved, when the step did not matter, as clearing up."""
    answers = []
    for at in range(1, 100):
        for name in names(place):
            (place / name).unlink()
        start(place, state)
        old = held(place)
        refused = stopped(monkeypatch, at, OSError(number, "refused"))
        if refused is None:
            break
        assert held(place) == old if refused else read().settings == FIRST
        answers.append(refused)
    assert answers.count(True) > 8 and answers[-2:] == [False, False]


@pytest.mark.parametrize("state", STATES)
def test_a_commit_that_fails_puts_the_old_file_back(place, state):
    """The same file where it could not be used, so with its mode."""
    start(place, state)
    old = held(place)
    before = read().mark
    with pytest.raises(RuntimeError), editing() as edit:
        assert edit.put_back is None
        edit.replace(FIRST)
        assert read().settings == FIRST
        raise RuntimeError("the commit")
    assert edit.put_back is True
    assert held(place) == old
    assert names(place) == ([update_policy.NAME] if old else [])
    # What was reviewed is there again, so the save can be tried again.
    assert read().mark == before


def test_a_file_that_cannot_be_put_back_is_said(place, monkeypatch):
    """The new settings hold, and the old ones stay beside them."""
    old = plant(place, SECOND)
    with pytest.raises(RuntimeError), editing() as edit:
        edit.replace(FIRST)
        monkeypatch.setattr(edit, "_rename", lambda *names: os.rename("", ""))
        raise RuntimeError("the commit")
    assert edit.put_back is False
    assert read().settings == FIRST
    assert (place / OLD).read_bytes() == old


def test_a_file_that_cannot_be_read_again_keeps_the_old_one_beside_it(place):
    old = plant(place, SECOND)
    with pytest.raises(RuntimeError), editing() as edit:
        edit.replace(FIRST)
        (place / update_policy.NAME).chmod(0o666)
        raise RuntimeError("the commit")
    assert edit.put_back is False
    assert (place / OLD).read_bytes() == old


def test_a_file_changed_by_hand_is_never_overwritten(place):
    """Neither by the save, nor by putting the old one back."""
    plant(place, FIRST)
    by_hand = dataclasses.replace(FIRST, deferral_days=9)
    with pytest.raises(FileChanged), editing() as edit:
        plant(place, by_hand)
        edit.replace(SECOND)
    assert read().settings == by_hand
    later = dataclasses.replace(FIRST, deferral_days=10)
    with pytest.raises(RuntimeError), editing() as edit:
        edit.replace(SECOND)
        plant(place, later)
        raise RuntimeError("the commit")
    assert (read().settings, names(place)) == (later, [update_policy.NAME])


def test_a_second_save_waits_and_is_then_refused(place, monkeypatch):
    with editing() as edit:
        with pytest.raises(SaveBusy) as refused, editing():
            pytest.fail("two saves at once")
        assert refused.value.reason == update_policy.BUSY
        edit.replace(FIRST)
    save(SECOND)
    assert read().settings == SECOND


def test_of_two_saves_at_once_one_wins(place, monkeypatch):
    """Each has reviewed the same file: the second finds another one."""
    monkeypatch.setattr(update_policy, "WAIT", 10)
    plant(place, FIRST)
    reviewed, results, ready = read().mark, [], threading.Barrier(8)

    def web(days):
        """One web process's save."""
        ready.wait()
        with editing() as edit:
            if edit.found.mark != reviewed:
                return results.append(None)
            edit.replace(dataclasses.replace(SECOND, deferral_days=days))
        results.append(days)

    threads = [threading.Thread(target=web, args=(days,)) for days in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    won = [days for days in results if days is not None]
    assert len(results) == 8 and len(won) == 1
    assert read().settings.deferral_days == won[0]
    assert names(place) == [update_policy.NAME]


class Owned:
    """``os`` for the module, where a file or directory (``kind``) belongs to
    another account."""

    def __init__(self, kind):
        self.kind = kind

    def __getattr__(self, name):
        return getattr(os, name)

    def fstat(self, fd):
        """The real answer but for the owner."""
        there = list(os.fstat(fd))
        if self.kind(there[stat.ST_MODE]):
            there[stat.ST_UID] = os.geteuid() + 1
        return os.stat_result(there)


def test_a_file_of_another_account_is_not_used(place, monkeypatch):
    """The updater refuses it, whatever it says; a save replaces it."""
    plant(place, SECOND)
    with monkeypatch.context() as patched:
        patched.setattr(update_policy, "os", Owned(stat.S_ISREG))
        assert read().state == DAMAGED and update_policy.writable()
        save(FIRST)
    assert read().settings == FIRST


@pytest.mark.parametrize("wrong", ["owner", 0o775, 0o757])
def test_a_directory_the_updater_does_not_trust_is_not_used(place, monkeypatch, wrong):
    """The updater refuses any file in it, so none is saved there."""
    before = plant(place, SECOND)
    if wrong == "owner":
        monkeypatch.setattr(update_policy, "os", Owned(stat.S_ISDIR))
    else:
        place.chmod(wrong)
    assert read().state == DAMAGED and not update_policy.writable()
    with pytest.raises(CannotSave) as refused:
        save(FIRST)
    assert refused.value.reason == update_policy.NOT_READY
    assert held(place) == before and names(place) == [update_policy.NAME]
    (place / update_policy.NAME).unlink()
    assert read().state == DAMAGED


@pytest.mark.parametrize("name", [update_policy.NAME, NEW, OLD])
def test_a_directory_in_the_way_is_said_before_a_save(place, name):
    (place / name).mkdir()
    assert not update_policy.writable()
    with pytest.raises(CannotSave) as refused:
        save(FIRST)
    assert refused.value.reason == update_policy.NOT_READY


@pytest.mark.parametrize(
    ("number", "reason"),
    [
        (errno.ENOSPC, update_policy.FULL),
        (errno.EDQUOT, update_policy.FULL),
        (errno.EROFS, update_policy.NOT_READY),
        (errno.EACCES, update_policy.NOT_READY),
        (errno.EIO, update_policy.REFUSED),
    ],
)
def test_a_refused_save_says_why(place, monkeypatch, number, reason):
    def refuse(self, name, data):
        """The server's answer to the new file."""
        raise OSError(number, "refused")

    monkeypatch.setattr(update_policy.Edit, "_make", refuse)
    with pytest.raises(CannotSave) as refused:
        save(FIRST)
    assert refused.value.reason == reason


def test_bytes_that_do_not_say_the_settings_are_never_written(place, monkeypatch):
    """The last look at what is written, by the updater's own form."""
    before = plant(place, SECOND)

    class Wrong:
        """``json``, which writes another choice than it was given."""

        loads = staticmethod(json.loads)

        @staticmethod
        def dumps(fields, **options):
            """The fields with a switch turned."""
            return json.dumps(fields | {"check": not fields["check"]}, **options)

    monkeypatch.setattr(update_policy, "json", Wrong)
    with pytest.raises(CannotSave):
        save(FIRST)
    assert held(place) == before


def test_the_audit_line_is_closed(place):
    """Every choice has a line of the pattern, short enough for System logs."""
    days = (0, 9, 10, 29, 30)
    cadences = [("hourly", None), ("daily", None)]
    cadences += [("weekly", day) for day in update_policy.WEEKDAYS]
    lines = set()
    for (cadence, day), wait, on in product(cadences, days, (True, False)):
        changes = {"cadence": cadence, "weekday": day, "deferral_days": wait}
        settings = dataclasses.replace(FIRST, check=on, campaign_hold=on, **changes)
        text = update_policy.line(settings)
        assert update_policy.line_values(text)["day"] == (day or "none")
        lines.add(text)
    assert len(lines) == len(cadences) * len(days) * 2
    longest = dataclasses.replace(
        FIRST, check=False, install=False, cadence="weekly", weekday="wednesday"
    )
    longest = dataclasses.replace(longest, deferral_days=30)
    for zone in timezone_names():
        text = update_policy.line(dataclasses.replace(longest, time_zone=zone))
        assert f" zone={canonical_timezone(zone)} " in text
        assert update_policy.line_values(text) and len(text) <= DETAIL_LIMIT
    good = update_policy.line(FIRST)
    assert good == (
        "check=on install=on cadence=daily day=none window=02:00-05:00 "
        "zone=America/New_York wait=2 hold=off"
    )
    for text in (
        good + "\n",
        good + " by=somebody",
        " " + good,
        good.replace("America/New_York", "America/Nowhere"),
        good.replace("America/New_York", "somebody@example.org"),
        good.replace("day=none", "day=monday"),
        good.replace("wait=2", "wait=31"),
        good.replace("wait=2", "wait=\u0662"),
        good.replace("02:00", "24:00"),
        None,
        [good],
    ):
        assert update_policy.line_values(text) is None, text


def test_nothing_of_django_is_needed_to_import_it():
    """``runtime_topology`` is to import it before Django is set up."""
    text = Path(update_policy.__file__).read_text(encoding="utf-8")
    top = re.findall(r"^(?:from|import) (\S+)", text, re.M)
    assert top and not [name for name in top if name.startswith((".", "django"))]
