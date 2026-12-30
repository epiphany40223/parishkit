"""The server's free disk space (#3768): the limits, whose disk it is, and a
reading that fails or hangs. What the pages say is test_system_health.py's."""

import json
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parishkit.stewardship import disk_space, health_probe, system_health
from parishkit.stewardship.deployment import load_deployment
from parishkit.stewardship.disk_space import (
    GB,
    LOW,
    NEARLY_FULL,
    DiskSpace,
    disk_state,
    elsewhere,
)
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.runtime_health import RuntimeHealth

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize(
    ("total", "backup", "low", "full"),
    [
        # A small disk: the floors decide.
        (20, None, 10, 2),
        (40, 0, 10, 2),
        # The size the spec's table shows: the shares decide.
        (80, None, 12, 4),
        # A large disk: the bounds decide.
        (500, None, 15, 5),
        # A large last backup needs more than the floor, or than the bound.
        (80, 4, 13, 4),
        (500, 10, 25, 5),
        # A small one changes nothing.
        (80, 1, 12, 4),
    ],
)
def test_each_limit_is_where_the_spec_says(total, backup, low, full):
    """At a limit the better state holds; one byte less and it does not."""
    size = None if backup is None else backup * GB

    def state(free):
        """The state with ``free`` bytes left."""
        return disk_state(total * GB, free, size)

    assert state(total * GB) is None
    assert state(low * GB) is None
    assert state(low * GB - 1) == LOW
    assert state(full * GB) == LOW
    assert state(full * GB - 1) == NEARLY_FULL
    assert state(0) == NEARLY_FULL


def test_the_written_limits_follow_the_code():
    """The operations spec and the help topic say the constants' numbers."""
    spec = (ROOT / "docs/specs/stewardship/operations/spec.md").read_text()
    assert (
        f"the largest of {disk_space.LOW_FLOOR // GB} GB, "
        f"{disk_space.LOW_PERCENT}% of the disk (at most "
        f"{disk_space.LOW_SHARE_MOST // GB} GB), and "
        f"{disk_space.UPDATE_IMAGES // GB} GB plus twice the last backup"
    ) in spec
    assert disk_space.UPDATE_BACKUPS == 2
    assert (
        f"{disk_space.FULL_PERCENT}% of the disk, but at least "
        f"{disk_space.FULL_LEAST // GB} GB and at most {disk_space.FULL_MOST // GB} GB"
    ) in spec
    topic = ROOT / "src/parishkit/stewardship/help/en/system-health.md"
    text = " ".join(topic.read_text().split())
    assert f"less than {disk_space.LOW_FLOOR // GB} GB is free" in text
    assert (
        f"less than {disk_space.FULL_PERCENT}% of the disk is free, but at "
        f"{disk_space.FULL_LEAST // GB} GB on a small disk and "
        f"{disk_space.FULL_MOST // GB} GB on a large one"
    ) in text


def test_whole_gb_are_rounded_down_and_an_unread_disk_has_no_state():
    """The page never promises more than there is, nor warns of a guess."""
    disk = DiskSpace(80 * GB - 1, 10 * GB - 1)
    assert (disk.total_gb, disk.free_gb) == (79, 9)
    unread = DiskSpace()
    assert (unread.total_gb, unread.free_gb, unread.state(GB)) == (None, None, None)


def site(root, **moved):
    """A deployment's paths, with the stores in ``moved`` set elsewhere."""
    environ = {"PARISHKIT_ROOT": str(root)} | {
        f"PARISHKIT_STEWARDSHIP_PATH_{name.upper()}": str(path)
        for name, path in moved.items()
    }
    return load_deployment(environ=environ).paths


@pytest.mark.parametrize(
    ("moved", "away"),
    [
        # The default installation, and one with its persistent folder moved.
        ({}, False),
        ({"persistent_root": "/srv/data"}, False),
        # The database alone, or everything web measures, is away.
        ({"postgresql": "/srv/database"}, True),
        ({"media": "/srv/media", "reports": "/srv/reports"}, True),
        ({"persistent_root": "/srv/data", "media": "/mnt/media"}, True),
        # One store stays with the database under the root.
        ({"media": "/srv/media"}, False),
        ({"reports": "/srv/reports"}, False),
        # Side by side, but perhaps a disk each.
        ({"postgresql": "/mnt/db", "media": "/mnt/media"}, True),
        ({"postgresql": "/srv/a/database", "media": "/srv/a/media"}, True),
        # Unless that is the site's persistent folder.
        (
            {
                "persistent_root": "/srv/a",
                "postgresql": "/srv/a/database",
                "media": "/srv/a/media",
            },
            False,
        ),
    ],
)
def test_a_database_on_another_path_is_told_from_the_settings(tmp_path, moved, away):
    """Only the settings are read: none of these folders exists."""
    assert elsewhere(site(tmp_path, **moved), "postgresql") is away


@pytest.mark.parametrize(
    ("moved", "away"),
    [
        ({}, False),
        ({"persistent_root": "/srv/data"}, False),
        ({"backups": "/mnt/backups"}, True),
        ({"backups": "/mnt/backups", "media": "/mnt/media"}, True),
    ],
)
def test_backups_on_another_path_are_told_from_the_settings(tmp_path, moved, away):
    """The same rule; the page's own sentence for them needs no reading."""
    paths = site(tmp_path, **moved)
    assert elsewhere(paths, "backups") is away
    assert runtime(paths).disk_space().backups_elsewhere is away


def runtime(paths):
    """A web process's health runtime over ``paths``."""
    return RuntimeHealth(SimpleNamespace(paths=paths), object(), Mock(), b"t" * 43)


def usages(monkeypatch, answer):
    """Have ``shutil.disk_usage`` answer ``answer(path)``; returns the asks."""
    asked = []

    def usage(path):
        asked.append(path)
        total, free = answer(path)
        return SimpleNamespace(total=total, used=total - free, free=free)

    monkeypatch.setattr(disk_space.shutil, "disk_usage", usage)
    return asked


def let_go(health, release):
    """End a reading that hangs, and wait for it.

    Left to end by itself, it asks for the other store while the next test
    counts what is asked (#4324).
    """
    release.set()
    health._disk.probe.thread.join(10)


def test_a_real_folder_is_measured(tmp_path):
    """Without a fake: this machine's own disk has a size."""
    paths = site(tmp_path)
    for name in ("reports", "media"):
        paths[name].mkdir(parents=True)
    disk = runtime(paths).disk_space()
    assert disk.total > 0 and 0 <= disk.free <= disk.total


def test_the_store_with_the_least_free_space_counts_and_is_kept(tmp_path, monkeypatch):
    """Two disks: the fuller one is told. A second page asks nothing."""
    paths = site(tmp_path)
    sizes = {paths["reports"]: (500 * GB, 90 * GB), paths["media"]: (80 * GB, 9 * GB)}
    asked = usages(monkeypatch, sizes.get)
    health = runtime(paths)
    assert health.disk_space() == DiskSpace(80 * GB, 9 * GB)
    assert health.disk_space() == DiskSpace(80 * GB, 9 * GB)
    assert asked == [paths["reports"], paths["media"]]
    assert health._disk.probe.ttl == 10


@pytest.mark.parametrize("fault", ["refused", "no size", "too much", "negative"])
def test_a_reading_that_fails_is_unknown_and_keeps_the_databases_place(
    tmp_path, monkeypatch, fault
):
    """No error, no guess from the other store, and the same second sentence."""
    paths = site(tmp_path, postgresql="/srv/database")

    def answer(path):
        if path == paths["reports"]:
            return 80 * GB, 40 * GB
        if fault == "refused":
            raise PermissionError("private")
        # A free space above the size, or below nothing, can't be.
        impossible = {"too much": (80, 81), "negative": (80, -1)}
        return impossible.get(fault, (0, 0))

    usages(monkeypatch, answer)
    assert runtime(paths).disk_space() == DiskSpace(database_elsewhere=True)


def test_a_disk_that_hangs_holds_no_page(tmp_path, monkeypatch):
    """The first page waits for the limit; later ones do not wait at all."""
    release, reading = Event(), Event()

    def answer(path):
        reading.set()
        release.wait(10)
        return 80 * GB, 40 * GB

    asked = usages(monkeypatch, answer)
    health = runtime(site(tmp_path))
    assert health._disk.probe.timeout == 1
    health._disk.probe.timeout = 0.05
    began = monotonic()
    try:
        for _ in range(20):
            assert health.disk_space() == DiskSpace()
        assert monotonic() - began < 5
        # The reading's thread may get no processor before the wait ends.
        assert reading.wait(5) and len(asked) == 1
    finally:
        let_go(health, release)


def logged(caplog):
    """Each line's level, kind and error type, as the process log writes it."""
    lines = [json.loads(SafeJsonFormatter().format(r)) for r in caplog.records]
    return [
        (line["level"], line["extra"]["failure_kind"], line["extra"].get("error_class"))
        for line in lines
    ]


def test_a_slow_reading_keeps_the_last_answer_for_a_minute(
    tmp_path, monkeypatch, caplog
):
    """A nearly full disk under load is still told; one that hangs on is not."""
    release, reading, slow, passed = Event(), Event(), [], [0]
    monkeypatch.setattr(health_probe, "monotonic", lambda: monotonic() + passed[0])

    def answer(path):
        if slow:
            reading.set()
            release.wait(10)
        return 80 * GB, 2 * GB

    asked = usages(monkeypatch, answer)
    health = runtime(site(tmp_path))
    known = DiskSpace(80 * GB, 2 * GB)
    try:
        assert health.disk_space() == known
        # The short limit only after the first reading, which does not hang
        # and must not be cut off by a slow machine.
        health._disk.probe.timeout = 0.05
        slow.append(True)
        passed[0] = 11
        # Who asks for the new reading, and who comes after.
        assert [health.disk_space() for _ in range(3)] == [known] * 3
        assert reading.wait(5) and len(asked) == 3
        assert logged(caplog) == []
        passed[0] = 61
        assert [health.disk_space() for _ in range(2)] == [DiskSpace()] * 2
        # It took too long: no error to name, and one line for all who ask.
        assert logged(caplog) == [("WARNING", "disk_space_unread", None)]
    finally:
        let_go(health, release)


def test_each_change_of_a_reading_is_logged_once_without_a_path(
    tmp_path, monkeypatch, caplog
):
    """One line when it fails, one when it works again, none in between."""
    caplog.set_level("INFO")
    paths, refused = site(tmp_path), []

    def answer(path):
        if refused:
            raise PermissionError(13, "private", str(path))
        return 80 * GB, 40 * GB

    usages(monkeypatch, answer)
    health = runtime(paths)
    health._disk.probe.ttl = 0
    for state in ([], [], [True], [True], [], []):
        refused[:] = state
        health.disk_space()
    assert logged(caplog) == [
        ("WARNING", "disk_space_unread", "builtins.PermissionError"),
        ("INFO", "disk_space_read_again", None),
    ]
    text = "".join(SafeJsonFormatter().format(record) for record in caplog.records)
    assert str(tmp_path) not in text and "private" not in text


def test_the_pages_read_the_web_processs_disk(settings, tmp_path, monkeypatch):
    """Without a health runtime, as on the command line, it is not known."""
    usages(monkeypatch, lambda path: (80 * GB, 41 * GB))
    settings.STEWARDSHIP_HEALTH_RUNTIME = runtime(site(tmp_path))
    assert system_health._disk() == DiskSpace(80 * GB, 41 * GB)
    settings.STEWARDSHIP_HEALTH_RUNTIME = None
    assert system_health._disk() == DiskSpace()
