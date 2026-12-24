"""One backup set: sealed dump, sealed files, manifest, record and retention.

pg_dump is not installed on the test host, so the dump step is replaced by a
stand-in that streams known bytes; the sealing, the archive, the manifest, the
record, the retention and every refusal are the real code.
"""

import errno
import io
import json
import shutil
import subprocess
import tarfile
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import backup, backup_sealing, observability
from parishkit.stewardship import runtime_provisioning as provisioning
from parishkit.stewardship.accounts.authority import SCHEMA_VERSION
from parishkit.stewardship.accounts.key_files import read_private, write_private
from parishkit.stewardship.audit import schemas
from parishkit.stewardship.audit import timeouts as audit_timeouts
from parishkit.stewardship.cli import main
from parishkit.stewardship.deployment import ServiceRole, load_deployment
from parishkit.stewardship.runtime_paths import RuntimeLayout, private_directory
from parishkit.stewardship.runtime_topology import _service_config

from .backup_keys import (
    OLD_STORED_KEY,
    private_key,
    private_pem,
    proof_code,
    public_pem,
    stored,
)

DUMP = b"PGDMP" + bytes(range(256)) * 40
# The applied set the backup command reads in its session, as Django's
# recorder returns it (keys are (app, name)).
MIGRATIONS = {
    ("stewardship_jobs", "0001_initial"): None,
    ("auth", "0001_initial"): None,
}


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    """A provisioned root with the operator's public key installed."""
    configuration = load_deployment(environ={"PARISHKIT_ROOT": str(tmp_path / "rt")})
    provisioning.provision_runtime(
        configuration, image="parishkit-stewardship:development"
    )
    # A throwaway ML-KEM-1024 pair: the private key as genpkey writes it, the
    # public key installed as the backup_data file, as the making command
    # writes it (#2548).
    (tmp_path / "private").write_text(private_pem(private_key()))
    layout = RuntimeLayout(configuration)
    private_directory(layout.credential_directory("backup_data"), create=True)
    write_private(layout.credential("backup_data"), public_pem(private_key()).encode())
    monkeypatch.setattr(
        backup,
        "dump_database",
        lambda configuration, sink, *, recipient, seconds: backup_sealing.seal(
            io.BytesIO(DUMP), sink, recipient=recipient, kind="database"
        ),
    )
    # No database here: as before the first setup, neither side has a version.
    monkeypatch.setattr(backup, "database_version", lambda: None)
    return _service_config(configuration, ServiceRole.BACKUP_WORKER)


class Clock:
    """``time`` for the backup module: it moves only when told to, or asleep."""

    def __init__(self):
        """Start at zero, with no sleep yet."""
        self.now, self.slept = 0, []

    def monotonic(self):
        """The current second."""
        return self.now

    def sleep(self, seconds):
        """Pass the time at once and keep the length."""
        self.now += seconds
        self.slept.append(seconds)


@pytest.fixture
def clock(monkeypatch):
    """Run the backup on a ``Clock``, so no wait is a real one."""
    clock = Clock()
    monkeypatch.setattr(backup, "time", clock)
    return clock


def archived(configuration, sink):
    """Archive the trees as they are now."""
    return backup.archive_files(
        configuration, sink, before=backup.tree_states(configuration)
    )


def opened(path, key):
    """Decrypt one sealed output with the human's key."""
    sink = io.BytesIO()
    kind, count, digest = backup_sealing.open_sealed(
        path.open("rb"), sink, private=backup_sealing.load_private(key)
    )
    return kind, count, digest, sink.getvalue()


def test_a_set_is_written_sealed_recorded_and_openable(deployment, tmp_path):
    """Both outputs open with the private key and the manifest names them."""
    # Uploaded branding is restored with the database that refers to it.
    branding = deployment.paths["media"] / "branding"
    branding.mkdir(parents=True, exist_ok=True)
    (branding / "logo.png").write_bytes(b"\x89PNG synthetic")
    records = []
    manifest = backup.run_backup(
        deployment, migrations=MIGRATIONS, record=lambda **facts: records.append(facts)
    )
    sets = list(deployment.paths["backups"].iterdir())
    assert len(sets) == 1 and backup.SET_NAME.match(sets[0].name)
    directory = sets[0]
    assert sorted(p.name for p in directory.iterdir()) == sorted(
        [backup.DUMP, backup.FILES, backup.MANIFEST]
    )
    assert all((directory / n).stat().st_mode & 0o777 == 0o600 for n in (backup.DUMP,))
    kind, count, digest, plain = opened(directory / backup.DUMP, tmp_path / "private")
    assert (kind, plain) == ("database", DUMP)
    assert manifest["database"]["plaintext_sha256"] == digest
    assert manifest["database"]["plaintext_bytes"] == count == len(DUMP)
    kind, count, digest, plain = opened(directory / backup.FILES, tmp_path / "private")
    assert kind == "files" and manifest["files"]["plaintext_sha256"] == digest
    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
        names = set(archive.getnames())
    layout = RuntimeLayout(deployment)
    web = layout.service_directory / "web.yaml"
    assert str(Path("config") / web.relative_to(deployment.paths["config"])) in names
    password = layout.database_password("web")
    assert (
        str(Path("credentials") / password.relative_to(deployment.paths["credentials"]))
        in names
    )
    assert "media/branding/logo.png" in names
    assert ".stewardship-provisioned.json" in names
    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
        # Tree roots are recorded owner-only, so extraction cannot widen them.
        roots = {m.name: m for m in archive.getmembers() if "/" not in m.name}
    assert {name: roots[name].mode for name in ("config", "credentials", "media")} == {
        "config": 0o700,
        "credentials": 0o700,
        "media": 0o700,
    }
    assert not any(name.startswith("backups") for name in names)
    written = json.loads((directory / backup.MANIFEST).read_text())
    assert written == manifest
    assert "password" not in json.dumps(manifest).lower()
    # What a restore needs (#608): the recorded image and the sorted set.
    assert manifest["image"] == "parishkit-stewardship:development"
    assert manifest["migrations"] == [
        ["auth", "0001_initial"],
        ["stewardship_jobs", "0001_initial"],
    ]
    assert records == [
        {
            "started_at": datetime.fromisoformat(manifest["started_at"]),
            "database_bytes": len(DUMP),
            "files_bytes": count,
            "manifest_digest": records[0]["manifest_digest"],
            "recipient_fingerprint": manifest["recipient_fingerprint"],
            "application_version": manifest["application_version"],
        }
    ]
    assert len(records[0]["manifest_digest"]) == 64


def test_a_media_file_removed_during_the_backup_is_left_out(deployment, monkeypatch):
    """Branding cleanup may delete a bundle mid-backup; that must not fail it."""
    branding = deployment.paths["media"] / "branding"
    branding.mkdir(parents=True, exist_ok=True)
    kept, removed = branding / "kept.png", branding / "removed.png"
    kept.write_bytes(b"kept")
    removed.write_bytes(b"removed")
    real = backup._file

    def vanishing(archive, name, path, **options):
        """Delete the second file just before it is opened, like a cleanup."""
        if path == removed:
            removed.unlink()
        return real(archive, name, path, **options)

    monkeypatch.setattr(backup, "_file", vanishing)
    sink = io.BytesIO()
    archived(deployment, sink)
    with tarfile.open(fileobj=io.BytesIO(sink.getvalue())) as archive:
        names = set(archive.getnames())
    assert "media/branding/kept.png" in names
    assert "media/branding/removed.png" not in names
    # Outside media a vanishing file is never left out.
    web = RuntimeLayout(deployment).service_directory / "web.yaml"

    def missing(archive, name, path, **options):
        """Make one configuration file disappear."""
        if path == web:
            raise FileNotFoundError(path)
        return real(archive, name, path, **options)

    monkeypatch.setattr(backup, "_file", missing)
    with pytest.raises(FileNotFoundError):
        archived(deployment, io.BytesIO())


def changing(monkeypatch, clock, passes, change):
    """Run ``change(pass number)`` inside the archive of each named pass.

    It runs as the first file is archived: after the dump and before the
    configuration files are read. Each dump takes a minute of ``clock``.
    Returns the list of ``seconds`` each was given, one per pass.
    """
    dumps = []
    dump, file = backup.dump_database, backup._file

    def counted(configuration, sink, *, recipient, seconds):
        """The fixture's dump, counted."""
        dumps.append(seconds)
        clock.now += 60
        return dump(configuration, sink, recipient=recipient, seconds=seconds)

    def interrupted(archive, name, path, **options):
        """Change the tree once, as the provisioning record is archived."""
        if name == backup.PROVISIONING_RECORD and len(dumps) in passes:
            change(len(dumps))
        return file(archive, name, path, **options)

    monkeypatch.setattr(backup, "dump_database", counted)
    monkeypatch.setattr(backup, "_file", interrupted)
    return dumps


def restarted(caplog):
    """The (level, category) of each logged restart, in order."""
    return [
        (record.levelname, kind)
        for record in caplog.records
        if (kind := str(getattr(record, "extra", {}).get("failure_kind"))).startswith(
            "backup_restarted_"
        )
    ]


@pytest.mark.parametrize("passes", [(1,), (1, 2)])
def test_a_replaced_credential_starts_the_set_again(
    deployment, tmp_path, clock, monkeypatch, caplog, passes
):
    """A key saved during the archive is in the set, beside a newer dump."""
    key = RuntimeLayout(deployment).credential_directory("parishsoft") / "credential"
    private_directory(key.parent, create=True)
    write_private(key, b"made-up key 0")
    dumps = changing(
        monkeypatch,
        clock,
        passes,
        lambda n: write_private(key, b"made-up key %d" % n),
    )
    records = []
    with caplog.at_level("INFO"):
        manifest = backup.run_backup(
            deployment, migrations=MIGRATIONS, record=lambda **f: records.append(f)
        )
    assert len(dumps) == len(passes) + 1 and len(records) == 1
    # Every pass, and the pause before it, shares the one dump limit.
    assert dumps == [7200, 7125, 7050][: len(dumps)]
    assert clock.slept == [backup.RESTART_PAUSE_SECONDS] * len(passes)
    assert restarted(caplog) == [
        ("INFO", "backup_restarted_credentials_changed")
    ] * len(passes)
    assert "made-up key" not in caplog.text and str(key) not in caplog.text
    (directory,) = deployment.paths["backups"].iterdir()
    assert {path.name for path in directory.iterdir()} == {
        backup.DUMP,
        backup.FILES,
        backup.MANIFEST,
    }
    for name, part in ((backup.DUMP, "database"), (backup.FILES, "files")):
        _, count, digest, plain = opened(directory / name, tmp_path / "private")
        assert manifest[part]["plaintext_sha256"] == digest
        assert manifest[part]["plaintext_bytes"] == count
    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
        member = f"credentials/{key.relative_to(deployment.paths['credentials'])}"
        assert archive.extractfile(member).read() == b"made-up key %d" % passes[-1]


def test_files_that_keep_changing_fail_the_run_as_before(
    deployment, clock, monkeypatch, caplog
):
    """Two restarts, then the missing-file refusal; no archive, no record."""
    web = RuntimeLayout(deployment).service_directory / "web.yaml"
    dumps = changing(
        monkeypatch,
        clock,
        (1, 2, 3),
        lambda n: write_private(web, b"changed: %d" % n),
    )
    records = []
    with caplog.at_level("INFO"), pytest.raises(FileNotFoundError) as refused:
        backup.run_backup(
            deployment, migrations=MIGRATIONS, record=lambda **f: records.append(f)
        )
    assert len(dumps) == 3 and records == []
    assert restarted(caplog) == [("INFO", "backup_restarted_config_changed")] * 2
    assert observability.failure_kind_of(refused.value) == (
        observability.FailureKind.FILESYSTEM
    )
    (directory,) = deployment.paths["backups"].iterdir()
    assert [path.name for path in directory.iterdir()] == [backup.DUMP]


def test_a_key_saved_during_the_first_dump_starts_again(
    deployment, clock, monkeypatch, caplog
):
    """No pass may pair its dump with files saved after it."""
    key = RuntimeLayout(deployment).credential_directory("parishsoft") / "credential"
    private_directory(key.parent, create=True)
    write_private(key, b"made-up key 0")
    dumps = changing(monkeypatch, clock, (), None)
    counted = backup.dump_database

    def saved_meanwhile(configuration, sink, **options):
        """Save a key while the first dump runs."""
        result = counted(configuration, sink, **options)
        if len(dumps) == 1:
            write_private(key, b"made-up key 1")
        return result

    monkeypatch.setattr(backup, "dump_database", saved_meanwhile)
    with caplog.at_level("INFO"):
        backup.run_backup(deployment, migrations=MIGRATIONS, record=lambda **f: None)
    assert len(dumps) == 2
    assert restarted(caplog) == [("INFO", "backup_restarted_credentials_changed")]


def test_no_restart_that_could_not_finish(deployment, clock, monkeypatch, caplog):
    """A restart needs time for its waits and a pass as long as the last."""
    web = RuntimeLayout(deployment).service_directory / "web.yaml"
    monkeypatch.setattr(backup, "DUMP_SECONDS", 60 + 45 + 59)
    dumps = changing(monkeypatch, clock, (1,), lambda n: write_private(web, b"changed"))
    with caplog.at_level("INFO"), pytest.raises(FileNotFoundError):
        backup.run_backup(deployment, migrations=MIGRATIONS, record=lambda **f: None)
    assert len(dumps) == 1 and restarted(caplog) == [] and clock.slept == []


class Saves:
    """A site whose settings are saved: selected in the files, then activated.

    ``snapshots`` holds the version active in the database at each dump.
    """

    def __init__(self, deployment, clock):
        """Start with one version active on both sides."""
        self.root = private_directory(deployment.paths["authority"], create=True)
        self.clock = clock
        self.active, self.due, self.snapshots = None, None, []
        self.select(after=0)

    def select(self, *, after=1):
        """Save a new version, activated ``after`` seconds (None: never)."""
        version = uuid4()
        write_private(self.root / f"{version}.yaml", b"made-up: version")
        write_private(
            self.root / "active.yaml",
            f"schema_version: {SCHEMA_VERSION}\nversion_id: {version}\n"
            f"digest: {'a' * 64}\n".encode(),
        )
        self.due = None if after is None else (self.clock.now + after, version)

    def database_version(self):
        """What the database has active now."""
        if self.due and self.clock.now >= self.due[0]:
            self.active = self.due[1]
        return self.active


@pytest.fixture
def saves(deployment, clock, monkeypatch):
    """``Saves`` behind the backup's database read."""
    saves = Saves(deployment, clock)
    monkeypatch.setattr(backup, "database_version", saves.database_version)
    return saves


def saving(monkeypatch, saves, in_dump=(), in_archive=()):
    """Save a setting during the named passes' dumps and archives."""
    dumps = changing(monkeypatch, saves.clock, in_archive, lambda n: saves.select())
    counted = backup.dump_database

    def dump(configuration, sink, **options):
        """Take the snapshot, then save while the dump goes on."""
        saves.snapshots.append(saves.database_version())
        if len(dumps) + 1 in in_dump:
            saves.select()
        return counted(configuration, sink, **options)

    monkeypatch.setattr(backup, "dump_database", dump)
    return dumps


def selected_in_set(deployment, tmp_path):
    """The ``active.yaml`` text in the one set's archive."""
    (directory,) = deployment.paths["backups"].iterdir()
    *_, plain = opened(directory / backup.FILES, tmp_path / "private")
    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
        (name,) = [n for n in archive.getnames() if n.endswith("/active.yaml")]
        return archive.extractfile(name).read().decode()


@pytest.mark.parametrize(
    ("before", "in_dump", "in_archive", "passes", "slept"),
    [
        # Selected just before the run, activated a second later: waited for.
        (1, (), (), 1, [1]),
        # An interrupted save, activated only while the first dump runs.
        (40, (), (), 2, [1] * 30 + [15]),
        (None, (1,), (), 2, [15]),
        (None, (), (1,), 2, [15]),
        (None, (2,), (1,), 3, [15, 15]),
    ],
    ids=["before", "activated-late", "first-dump", "archive", "repeat"],
)
def test_a_set_holds_one_active_version(
    deployment,
    tmp_path,
    saves,
    monkeypatch,
    caplog,
    before,
    in_dump,
    in_archive,
    passes,
    slept,
):
    """Whenever a setting is saved, the files name the dump's active version."""
    assert saves.database_version() is not None
    if before is not None:
        saves.select(after=before)
    dumps = saving(monkeypatch, saves, in_dump, in_archive)
    with caplog.at_level("INFO"):
        backup.run_backup(deployment, migrations=MIGRATIONS, record=lambda **f: None)
    assert len(dumps) == passes
    assert f"version_id: {saves.snapshots[-1]}" in selected_in_set(deployment, tmp_path)
    assert restarted(caplog) == [("INFO", "backup_restarted_config_changed")] * (
        passes - 1
    )
    assert saves.clock.slept == slept
    assert not any(str(version) in caplog.text for version in saves.snapshots)


@pytest.mark.parametrize("site", ["halted", "unreadable", "missing"])
def test_a_site_that_disagrees_for_good_is_still_backed_up(
    deployment, tmp_path, saves, monkeypatch, caplog, site
):
    """After one bounded wait, which counts against the dump's limit."""
    active = saves.database_version()
    if site == "halted":
        saves.select(after=None)
    elif site == "unreadable":
        write_private(saves.root / "active.yaml", b"made-up: damage")
    else:
        (saves.root / "active.yaml").unlink()
    dumps = saving(monkeypatch, saves)
    records = []
    with caplog.at_level("INFO"):
        backup.run_backup(
            deployment, migrations=MIGRATIONS, record=lambda **f: records.append(f)
        )
    assert dumps == [backup.DUMP_SECONDS - backup.VERSIONS_WAIT_SECONDS]
    assert len(records) == 1 and saves.snapshots == [active]
    assert restarted(caplog) == []


@pytest.mark.parametrize("change", ["remove", "add", "truncate"])
def test_an_archive_of_a_changed_tree_is_refused(deployment, monkeypatch, change):
    """A file that goes, appears or is cut short while read is noticed."""
    services = RuntimeLayout(deployment).service_directory
    web = services / "web.yaml"
    real, add = backup._file, tarfile.TarFile.addfile

    def between(archive, name, path, **options):
        """Change the listed tree just before ``web.yaml`` is opened."""
        if path == web and change == "remove":
            web.unlink()
        if path == web and change == "add":
            # As a new configuration version: the listing misses it.
            write_private(services / "new-version.yaml", b"new: 1")
        return real(archive, name, path, **options)

    def cut(archive, entry, stream=None):
        """Empty ``web.yaml`` once its size has been taken."""
        if change == "truncate" and entry.name.endswith("services/web.yaml"):
            web.write_bytes(b"")
        return add(archive, entry, stream)

    monkeypatch.setattr(backup, "_file", between)
    monkeypatch.setattr(tarfile.TarFile, "addfile", cut)
    with pytest.raises(backup.FilesChanged) as refused:
        archived(deployment, io.BytesIO())
    assert refused.value.tree == "config"


def test_a_real_read_error_is_not_a_changed_file(deployment, monkeypatch):
    """An I/O error in a still tree ends the run at once, as before."""
    web = RuntimeLayout(deployment).service_directory / "web.yaml"
    real = backup._file

    def broken(archive, name, path, **options):
        """Fail as a bad disk does."""
        if path == web:
            raise OSError(errno.EIO, "synthetic")
        return real(archive, name, path, **options)

    monkeypatch.setattr(backup, "_file", broken)
    with pytest.raises(OSError) as refused:
        archived(deployment, io.BytesIO())
    assert not isinstance(refused.value, backup.FilesChanged)


def test_the_size_bound_refuses_before_reading_a_file(deployment, monkeypatch):
    """A file larger than what remains of the bound is refused unread."""
    branding = deployment.paths["media"] / "branding"
    branding.mkdir(parents=True, exist_ok=True)
    (branding / "large.png").write_bytes(b"x" * 4096)
    monkeypatch.setattr(backup, "MAX_FILES_BYTES", 2048)
    with pytest.raises(ConfigError, match="exceed the backup bound"):
        archived(deployment, io.BytesIO())


def test_an_authority_outside_the_archived_trees_refuses_the_run(deployment, tmp_path):
    """A moved authority store would silently be missing from every set."""
    moved = replace(
        deployment,
        paths=replace(
            deployment.paths,
            values={**deployment.paths.values, "authority": tmp_path / "elsewhere"},
        ),
    )
    with pytest.raises(ConfigError, match="authority store"):
        backup.run_backup(moved, migrations=MIGRATIONS, record=lambda **facts: None)
    assert not any(deployment.paths["backups"].iterdir())


def name(when):
    """A set name for one UTC start time."""
    return when.strftime("%Y%m%dT%H%M%SZ")


NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)


def test_a_backup_needs_the_applied_set_and_the_recorded_image(deployment):
    """No set is written without the migrations or the image it records."""
    with pytest.raises(ConfigError, match="applied migrations"):
        backup.run_backup(deployment, migrations={}, record=lambda **facts: None)
    record = RuntimeLayout(deployment).provisioning_record
    value = json.loads(record.read_text())
    write_private(record, json.dumps({**value, "image": ""}).encode())
    with pytest.raises(ConfigError, match="names no image"):
        backup.run_backup(
            deployment, migrations=MIGRATIONS, record=lambda **facts: None
        )
    assert not any(deployment.paths["backups"].iterdir())


def test_retention_keeps_the_tiers_and_only_dated_directories(deployment, monkeypatch):
    """Sets the rules do not keep go; failed runs and other names stay."""
    backups = deployment.paths["backups"]
    # Two sets a day for 60 days, the newest six hours before the new run.
    sets = [name(NOW - timedelta(hours=6 + 12 * step)) for step in range(120)]
    for set_name in sets:
        (backups / set_name).mkdir(mode=0o700)
        (backups / set_name / backup.MANIFEST).write_text("{}")
    (backups / "operator-notes").mkdir(mode=0o700)
    # Pattern-shaped but not a real time: never treated as a set.
    (backups / "20261399T000000Z").mkdir(mode=0o700)
    (backups / "20261399T000000Z" / backup.MANIFEST).write_text("{}")
    # A failed run's directory has no manifest: it never counts, and
    # retention leaves it (the newest, under a day old, outlives the run's
    # own removal of failed directories too).
    failed = backups / name(NOW - timedelta(hours=1))
    failed.mkdir(mode=0o700)
    (failed / backup.DUMP).write_bytes(b"partial")
    monkeypatch.setattr(backup, "datetime", FrozenClock)
    backup.run_backup(deployment, migrations=MIGRATIONS, record=lambda **facts: None)
    remaining = {p.name for p in backups.iterdir()}
    assert {"operator-notes", "20261399T000000Z", failed.name} <= remaining
    kept = sorted(n for n in remaining & set(sets))
    assert kept == sorted(backup.retained(sets + [name(NOW)], NOW) - {name(NOW)})
    assert name(NOW) in remaining
    assert len(kept) < len(sets)


class FrozenClock(datetime):
    """``datetime`` whose ``now`` is NOW, for the backup run's clock."""

    @classmethod
    def now(cls, tz=None):
        return NOW


def at(*args):
    """One UTC time."""
    return datetime(*args, tzinfo=UTC)


@pytest.fixture
def no_floor(monkeypatch):
    """Drop the newest-sets floor to one, so the date tiers alone decide."""
    monkeypatch.setattr(backup, "MINIMUM_SETS", 1)


def test_many_deploy_backups_in_one_day_keep_the_daily_anchors(no_floor):
    """Forty sets in one day do not push out the twice-daily history."""
    scheduled = [
        name(at(2026, 9, 28, 2) - timedelta(hours=12 * step)) for step in range(40)
    ]
    deploys = [name(at(2026, 9, 28, 14) + timedelta(minutes=15 * n)) for n in range(40)]
    keep = backup.retained(scheduled + deploys, at(2026, 9, 29, 0, 30))
    # Every deploy set is inside the recent window.
    assert set(deploys) <= keep
    # Older than the window: one set per UTC day survives, the day's newest.
    old = sorted(n for n in scheduled if backup.set_started(n) < at(2026, 9, 22))
    days = {n[:8] for n in old}
    assert sorted(n for n in old if n in keep) == sorted(
        max(n for n in old if n[:8] == day) for day in days
    )


def test_day_and_month_boundaries_are_utc(no_floor):
    """A set a second before midnight UTC belongs to the earlier day and month."""
    now = at(2026, 9, 29, 12)
    sets = [
        name(at(2026, 8, 31, 23, 59, 59)),
        name(at(2026, 9, 1, 0, 0, 0)),
        name(at(2026, 9, 1, 0, 0, 1)),
        # The 30 daily anchors reach back to August 31 (today is day 1), so
        # August 30 is out: its sets are neither anchors nor the month's newest.
        name(at(2026, 8, 30, 1)),
        name(at(2026, 8, 30, 2)),
        name(at(2026, 8, 29, 1)),
        name(at(2026, 8, 29, 2)),
        # Twelve months back is October 2025; September 2025 is out.
        name(at(2025, 10, 1, 0)),
        name(at(2025, 10, 31, 23, 59, 59)),
        name(at(2025, 9, 30, 23, 59, 59)),
    ]
    keep = backup.retained(sets, now)
    assert keep == {
        name(at(2026, 8, 31, 23, 59, 59)),
        name(at(2026, 9, 1, 0, 0, 1)),
        name(at(2025, 10, 31, 23, 59, 59)),
    }


def test_the_newest_set_is_always_kept(no_floor):
    """Even when it is older than every window, and even if alone."""
    now = at(2026, 9, 29)
    assert backup.retained([], now) == set()
    ancient = [name(at(2024, 1, day)) for day in range(1, 4)]
    assert backup.retained(ancient, now) == {ancient[-1]}


def test_the_recent_window_keeps_every_set(no_floor):
    """All sets from the last week stay; eight days back only the anchor."""
    now = at(2026, 9, 29, 12)
    recent = [name(now - timedelta(days=6, hours=23, minutes=n)) for n in range(5)]
    older = [name(now - timedelta(days=8, minutes=n)) for n in range(5)]
    keep = backup.retained(recent + older, now)
    assert set(recent) <= keep
    assert keep & set(older) == {max(older)}


def test_the_floor_survives_a_forward_clock_jump():
    """A year's jump ages every set out of the tiers; the newest 14 stay."""
    sets = [name(at(2026, 9, 1, 2) + timedelta(hours=12 * n)) for n in range(40)]
    keep = backup.retained(sets, at(2027, 12, 1))
    assert keep == set(sets[-backup.MINIMUM_SETS :])


def put_sets(backups, names):
    """Write complete local sets with the given names."""
    for set_name in names:
        (backups / set_name).mkdir(mode=0o700)
        (backups / set_name / backup.MANIFEST).write_text("{}")


@pytest.mark.parametrize(
    ("taken", "now", "reason"),
    [
        # The clock jumped forward: the new set is days after the last one.
        (NOW + timedelta(days=3), NOW + timedelta(days=3), "gap"),
        # The clock went back: an existing set is dated after "now".
        (None, NOW - timedelta(days=30), "future_set"),
    ],
)
def test_a_suspect_clock_pauses_host_retention(
    deployment, taken, now, reason, caplog, no_floor
):
    """Nothing is pruned, and a WARNING names why, when the clock looks wrong."""
    backups = deployment.paths["backups"]
    sets = [name(NOW - timedelta(days=40, hours=n)) for n in range(5)] + [name(NOW)]
    put_sets(backups, sets + ([name(taken)] if taken else []))
    backup._prune(backups, now)
    assert set(sets) <= {p.name for p in backups.iterdir()}
    assert any(
        record.levelname == "WARNING"
        and getattr(record, "extra", {}).get("failure_kind")
        == f"backup_retention_paused_{reason}"
        for record in caplog.records
    )


def test_a_normal_gap_does_not_pause_retention(deployment, no_floor):
    """Twelve hours after the previous set, pruning goes ahead."""
    backups = deployment.paths["backups"]
    old = [name(NOW - timedelta(days=40, hours=n)) for n in range(5)]
    put_sets(backups, old + [name(NOW - timedelta(hours=12)), name(NOW)])
    backup._prune(backups, NOW)
    assert not set(old[1:]) & {p.name for p in backups.iterdir()}


def hold_copy_lock(backups):
    """Hold the copy lock (an exclusive flock on the directory), as a copy does."""
    import fcntl
    import os

    descriptor = os.open(backups, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return descriptor


@pytest.mark.parametrize(("past", "level"), [(3, "INFO"), (4, "WARNING")])
def test_a_held_copy_lock_pauses_host_retention(
    deployment, no_floor, caplog, past, level
):
    """A copy mid-upload: nothing pruned; INFO, or WARNING from four sets past.

    Retention only tries the lock (#235, "Retention"), so the backup is not
    held up; the next prune, with the lock free, goes ahead.
    """
    import logging
    import os

    caplog.set_level(logging.INFO)
    backups = deployment.paths["backups"]
    old = [name(NOW - timedelta(days=40, hours=n)) for n in range(past + 1)]
    put_sets(backups, old + [name(NOW - timedelta(hours=12)), name(NOW)])
    descriptor = hold_copy_lock(backups)
    try:
        backup._prune(backups, NOW)
    finally:
        os.close(descriptor)
    assert set(old) <= {p.name for p in backups.iterdir()}
    paused = [
        record.levelname
        for record in caplog.records
        if getattr(record, "extra", {}).get("failure_kind")
        == "backup_retention_paused_copy"
    ]
    assert paused == [level]
    backup._prune(backups, NOW)
    assert not set(old[1:]) & {p.name for p in backups.iterdir()}


def test_retention_holds_the_copy_lock_while_it_prunes(
    deployment, no_floor, monkeypatch
):
    """No copy can start on a set while retention removes it."""
    import fcntl
    import os

    backups = deployment.paths["backups"]
    old = [name(NOW - timedelta(days=40, hours=n)) for n in range(3)]
    put_sets(backups, old + [name(NOW - timedelta(hours=12)), name(NOW)])
    seen, remove = [], backup.shutil.rmtree

    def removing(path):
        descriptor = os.open(backups, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append("free")
        except BlockingIOError:
            seen.append("held")
        finally:
            os.close(descriptor)
        remove(path)

    monkeypatch.setattr(backup.shutil, "rmtree", removing)
    backup._prune(backups, NOW)
    assert seen == ["held", "held"]


def test_a_backups_link_is_never_locked_or_pruned(deployment, tmp_path):
    """The lock opens the directory without following a link."""
    real = tmp_path / "real-backups"
    real.mkdir(mode=0o700)
    link = tmp_path / "linked-backups"
    link.symlink_to(real)
    with pytest.raises(OSError):
        backup._prune(link, NOW)


def failed_set(backups, when):
    """Write a failed run's directory: a partial dump and no manifest."""
    directory = backups / name(when)
    directory.mkdir(mode=0o700)
    (directory / backup.DUMP).write_bytes(b"partial")
    return directory


def removals(caplog):
    """The levels of the process log's failed-set lines, in order."""
    return [
        record.levelname
        for record in caplog.records
        if getattr(record, "extra", {}).get("failure_kind")
        == "backup_failed_set_removed"
    ]


def test_a_run_removes_failed_sets_and_nothing_else(
    deployment, tmp_path, monkeypatch, caplog
):
    """Old manifest-less sets go as a run starts; everything else stays (#2704).

    Kept: a complete set, the newest failed set (under a day old), names
    that are no set, a link (and what it points to), a set whose manifest is
    a dangling link, a failed set dated after the run, and the run's own.
    """
    caplog.set_level("INFO", logger="parishkit.stewardship")
    backups = deployment.paths["backups"]
    old = [failed_set(backups, NOW - timedelta(days=d)) for d in (3, 40)]
    newest = failed_set(backups, NOW - timedelta(hours=23))
    future = failed_set(backups, NOW + timedelta(minutes=30))
    put_sets(backups, [name(NOW - timedelta(days=2))])
    for other in ("operator-notes", "20261399T000000Z"):
        (backups / other).mkdir(mode=0o700)
    dangling = backups / name(NOW - timedelta(days=5))
    dangling.mkdir(mode=0o700)
    (dangling / backup.MANIFEST).symlink_to(tmp_path / "nowhere")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("kept")
    link = backups / name(NOW - timedelta(days=4))
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(backup, "datetime", FrozenClock)
    backup.run_backup(deployment, migrations=MIGRATIONS, record=lambda **facts: None)
    remaining = {path.name for path in backups.iterdir()}
    assert not {path.name for path in old} & remaining
    assert {
        newest.name,
        future.name,
        name(NOW - timedelta(days=2)),
        "operator-notes",
        "20261399T000000Z",
        dangling.name,
        link.name,
        name(NOW),
    } <= remaining
    assert link.is_symlink() and (outside / "keep").read_text() == "kept"
    assert (backups / name(NOW) / backup.MANIFEST).is_file()
    assert removals(caplog) == ["INFO", "INFO"]


def test_the_newest_failed_set_goes_once_a_day_old(deployment):
    """The newest failed set is kept for a day, then removed like the rest."""
    backups = deployment.paths["backups"]
    newest = failed_set(backups, NOW - timedelta(hours=23, minutes=59))
    backup._remove_failed_sets(backups, name(NOW))
    assert newest.exists()
    backup._remove_failed_sets(backups, name(NOW + timedelta(minutes=1)))
    assert not newest.exists()


def test_the_running_set_is_never_removed_or_counted(deployment):
    """The run's own manifest-less directory is neither removed nor the newest.

    Were it counted, the failed set an hour before it would no longer be the
    newest and would go.
    """
    backups = deployment.paths["backups"]
    current = failed_set(backups, NOW)
    earlier = failed_set(backups, NOW - timedelta(hours=1))
    backup._remove_failed_sets(backups, current.name)
    assert current.exists() and earlier.exists()
    assert backup.failed_sets(backups, current.name) == [earlier]


def test_a_failed_set_that_cannot_be_removed_does_not_stop_the_run(
    deployment, monkeypatch, caplog
):
    """A removal that fails is a WARNING; the other removals and the run go on."""
    backups = deployment.paths["backups"]
    stuck, other = (failed_set(backups, NOW - timedelta(days=d)) for d in (3, 2))
    failed_set(backups, NOW - timedelta(hours=1))
    remove = backup.shutil.rmtree

    def removing(path):
        if path == stuck:
            raise PermissionError("synthetic")
        remove(path)

    monkeypatch.setattr(backup.shutil, "rmtree", removing)
    caplog.set_level("INFO", logger="parishkit.stewardship")
    backup._remove_failed_sets(backups, name(NOW))
    assert stuck.exists() and not other.exists()
    assert removals(caplog) == ["INFO"]
    assert any(
        record.levelname == "WARNING"
        and getattr(record, "extra", {}).get("failure_kind") == "filesystem_unavailable"
        for record in caplog.records
    )


def test_refusals_leave_no_record(deployment, tmp_path):
    """A symlink in a tree, a missing key and a failed dump record nothing."""
    records = []
    layout = RuntimeLayout(deployment)
    link = deployment.paths["config"] / "stray"
    link.symlink_to(tmp_path / "private")
    with pytest.raises(ConfigError, match="non-regular"):
        backup.run_backup(
            deployment,
            migrations=MIGRATIONS,
            record=lambda **facts: records.append(facts),
        )
    link.unlink()
    # The failed set stays for inspection, without a manifest; a second run
    # in the same second would find its name taken, so clear it here.
    (failed,) = deployment.paths["backups"].iterdir()
    assert not (failed / backup.MANIFEST).exists()
    shutil.rmtree(failed)
    key = layout.credential("backup_data")
    kept = key.read_bytes()
    key.unlink()
    with pytest.raises(ConfigError):
        backup.run_backup(
            deployment,
            migrations=MIGRATIONS,
            record=lambda **facts: records.append(facts),
        )
    write_private(key, kept)

    def failing(configuration, sink, *, recipient, seconds):
        raise ConfigError("The database dump did not complete.")

    backup.dump_database, original = failing, backup.dump_database
    try:
        with pytest.raises(ConfigError, match="did not complete"):
            backup.run_backup(
                deployment,
                migrations=MIGRATIONS,
                record=lambda **facts: records.append(facts),
            )
    finally:
        backup.dump_database = original
    assert records == []
    for directory in deployment.paths["backups"].iterdir():
        assert not (directory / backup.MANIFEST).exists()


def test_dump_uses_the_password_environment_and_needs_pg_dump(deployment, monkeypatch):
    """The password reaches pg_dump only through its environment."""
    monkeypatch.undo()  # Drop the fixture's stand-in: exercise the real dump step.
    recipient = backup_sealing.Recipient.load(
        RuntimeLayout(deployment).credential("backup_data")
    )
    monkeypatch.setattr(backup.shutil, "which", lambda name: None)
    with pytest.raises(ConfigError, match="not installed"):
        backup.dump_database(deployment, io.BytesIO(), recipient=recipient)
    calls = []

    class Process:
        """A pg_dump that streams the known bytes and exits cleanly."""

        def __init__(self, command, **options):
            calls.append((command, options))
            self.stdout, self.returncode = io.BytesIO(DUMP), 0
            self.stderr = io.BytesIO(b"pg_dump: warning: synthetic\n")

        def wait(self, timeout=None):
            return self.returncode

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/pg_dump")
    monkeypatch.setattr(backup.subprocess, "Popen", Process)
    sink = io.BytesIO()
    count, _ = backup.dump_database(deployment, sink, recipient=recipient)
    assert count == len(DUMP)
    command, options = calls[0]
    password = read_private(deployment.postgres.password_file).decode().strip()
    assert options["env"]["PGPASSWORD"] == password
    assert password not in " ".join(command)
    # pg_dump never reads the terminal or the cron job's input (PS-R-005).
    assert options["stdin"] is backup.subprocess.DEVNULL
    assert command[:2] == ["/usr/bin/pg_dump", "--format=custom"]
    # Owners and ACLs carry every REVOKE from PUBLIC and every runtime grant.
    assert "--no-owner" not in command and "--no-acl" not in command
    assert command[command.index("--username") + 1] == deployment.postgres.user
    assert deployment.postgres.user == "pk_stewardship_backup_worker"


@pytest.mark.parametrize("failure", ["exit", "empty"])
def test_a_failed_dump_is_refused_and_named_by_a_reviewed_event(
    deployment, monkeypatch, caplog, capsys, failure
):
    """A nonzero exit or an empty dump refuses with the backup_dump_failed kind.

    The check formats the record exactly as production does: pg_dump's own
    text never reaches the log, and the event survives the formatter.
    """
    from parishkit.stewardship.observability import SafeJsonFormatter

    monkeypatch.undo()
    recipient = backup_sealing.Recipient.load(
        RuntimeLayout(deployment).credential("backup_data")
    )
    # A canary pg_dump message; the padding checks a chatty stderr drains.
    noise = b"pg_dump: error: secret " + b"x" * 200000

    class Process:
        """A pg_dump that fails, or that says nothing at all."""

        def __init__(self, command, **options):
            self.stdout = io.BytesIO(DUMP if failure == "exit" else b"")
            self.stderr = io.BytesIO(noise + b"\n")
            self.returncode = 1 if failure == "exit" else 0

        def wait(self, timeout=None):
            return self.returncode

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/pg_dump")
    monkeypatch.setattr(backup.subprocess, "Popen", Process)
    with (
        caplog.at_level("ERROR", logger="parishkit.stewardship"),
        pytest.raises(ConfigError, match="did not complete"),
    ):
        backup.dump_database(deployment, io.BytesIO(), recipient=recipient)
    formatted = [SafeJsonFormatter().format(record) for record in caplog.records]
    events = [json.loads(line) for line in formatted]
    assert any(
        event["message"] == "startup_rejected"
        and event["extra"].get("failure_kind") == "backup_dump_failed"
        for event in events
    )
    # pg_dump's text is never logged, not even before the formatter drops it.
    assert not any("secret" in line for line in formatted)
    assert "secret" not in caplog.text
    assert not any("secret" in record.getMessage() for record in caplog.records)
    assert capsys.readouterr().out == ""


class StalledDump:
    """A fake pg_dump whose output stalls until a signal ends it (#2671 H6).

    No real process is started and nothing is signalled: ``terminate`` and
    ``kill`` only note the signal and, when the fake honours it, end the
    output and set the exit status. ``wait`` never sleeps: it raises
    ``TimeoutExpired`` at once while the fake is still "running".
    """

    def __init__(self, *, ends_on_term):
        """Start "running", with stdout blocked until the fake ends."""
        self.ends_on_term = ends_on_term
        self.signals = []
        self.returncode = None
        self.ended = threading.Event()
        self.stdout = self.Output(self.ended)
        self.stderr = io.BytesIO(b"")

    class Output(io.RawIOBase):
        """A stdout that blocks until the fake ends, then reads as empty."""

        def __init__(self, ended):
            super().__init__()
            self.ended = ended

        def readable(self):
            return True

        def readinto(self, buffer):
            """Block until the fake ends (bounded, so a bug cannot hang)."""
            self.ended.wait(timeout=10)
            return 0

    def _end(self, status):
        """End the fake with ``status``, as a reaped child would."""
        self.returncode = status
        self.ended.set()

    def terminate(self):
        """Note TERM; end only if this fake honours it."""
        self.signals.append("TERM")
        if self.ends_on_term:
            self._end(-15)

    def kill(self):
        """Note KILL and end."""
        self.signals.append("KILL")
        self._end(-9)

    def wait(self, timeout=None):
        """The exit status, or ``TimeoutExpired`` at once while running."""
        if self.returncode is None:
            raise subprocess.TimeoutExpired("pg_dump", timeout)
        return self.returncode


def _stalled(monkeypatch, process):
    """Run the real dump step against ``process``; return the Popen options."""
    monkeypatch.undo()
    options = {}

    def start(command, **given):
        options.update(given)
        return process

    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/pg_dump")
    monkeypatch.setattr(backup.subprocess, "Popen", start)
    return options


def _durable(monkeypatch, *, error=None):
    """Capture (or fail) the durable timeout write; return what it was given.

    ``audit.timeouts._write`` is the part of ``record_timeout`` that opens a
    database connection, so the process-log line before it stays real.
    """
    written = []

    def write(event, level, settings_dict, **values):
        written.append({"event": event, "level": level, **values})
        if error is not None:
            raise error

    monkeypatch.setattr(audit_timeouts, "_write", write)
    return written


def _logged(caplog):
    """The process log's records as the production formatter writes them."""
    from parishkit.stewardship.observability import SafeJsonFormatter

    formatter = SafeJsonFormatter()
    return [json.loads(formatter.format(record)) for record in caplog.records]


@pytest.mark.parametrize("ends_on_term", [True, False])
def test_a_stalled_dump_is_stopped_at_its_limit_and_logged(
    deployment, monkeypatch, caplog, ends_on_term
):
    """Past the limit pg_dump gets TERM, then KILL only if TERM did not end it.

    The stop is logged with what, the limit and the elapsed time (PS-R-014),
    then the reviewed ``backup_dump_failed`` refusal (PS-R-013, #2671 H6).
    The same facts go to the durable timeout entry System logs shows
    (#2889): a WARNING ``task_timed_out`` naming ``backup_dump``, bound to
    no task.
    """
    recipient = backup_sealing.Recipient.load(
        RuntimeLayout(deployment).credential("backup_data")
    )
    process = StalledDump(ends_on_term=ends_on_term)
    options = _stalled(monkeypatch, process)
    written = _durable(monkeypatch)
    with (
        caplog.at_level("WARNING", logger="parishkit.stewardship"),
        pytest.raises(ConfigError, match="took too long"),
    ):
        backup.dump_database(
            deployment, io.BytesIO(), recipient=recipient, seconds=0.05
        )
    assert options["stdin"] is subprocess.DEVNULL
    assert process.signals == (["TERM"] if ends_on_term else ["TERM", "KILL"])
    events = _logged(caplog)
    timeouts = [event for event in events if event["message"] == "task_timed_out"]
    assert len(timeouts) == 1
    extra = timeouts[0]["extra"]
    assert extra["timeout"] == "backup_dump"
    assert extra["limit_seconds"] == 0  # 0.05 s, as whole seconds
    assert extra["elapsed_seconds"] >= 0
    failed = [
        index
        for index, event in enumerate(events)
        if event["extra"].get("failure_kind") == "backup_dump_failed"
    ]
    assert failed and failed[0] > events.index(timeouts[0])
    (entry,) = written
    assert entry["event"] is observability.Event.TASK_TIMED_OUT
    assert entry["level"] == "WARNING"
    assert entry["what"] == "backup_dump"
    assert entry["limit_seconds"] == 0.05
    assert entry["elapsed_seconds"] >= 0.05
    assert entry["task_id"] is None
    # Python's closed set admits the name, so the context is built, not
    # dropped; SQL's copy is the PostgreSQL test's (0221).
    assert "backup_dump" in schemas.TIMEOUT_KINDS
    context = audit_timeouts.timeout_context(
        what=entry["what"],
        limit_seconds=entry["limit_seconds"],
        elapsed_seconds=entry["elapsed_seconds"],
    )
    assert context == {"what": "backup_dump", "limit_seconds": 0, "elapsed_seconds": 0}


def test_a_failed_durable_timeout_write_keeps_the_dump_refusal(
    deployment, monkeypatch, caplog
):
    """A database that refuses the entry changes nothing about the refusal.

    Recording is best effort (#2889): the process-log line, the reason the
    durable copy failed and the ``backup_dump_failed`` refusal are all
    logged, and the dump still raises its own error.
    """
    from django.db import DatabaseError

    recipient = backup_sealing.Recipient.load(
        RuntimeLayout(deployment).credential("backup_data")
    )
    process = StalledDump(ends_on_term=True)
    _stalled(monkeypatch, process)
    written = _durable(monkeypatch, error=DatabaseError("refused"))
    with (
        caplog.at_level("WARNING", logger="parishkit.stewardship"),
        pytest.raises(ConfigError, match="took too long"),
    ):
        backup.dump_database(
            deployment, io.BytesIO(), recipient=recipient, seconds=0.05
        )
    assert [entry["what"] for entry in written] == ["backup_dump"]
    events = _logged(caplog)
    stopped = [event for event in events if event["message"] == "task_timed_out"]
    # The stop's line first, then the failed durable write's own line.
    assert stopped[0]["extra"]["timeout"] == "backup_dump"
    assert len(stopped) == 2 and "timeout" not in stopped[1]["extra"]
    assert any(
        event["extra"].get("failure_kind") == "backup_dump_failed" for event in events
    )


def test_a_sealer_failure_stops_pg_dump_and_is_raised(deployment, monkeypatch, caplog):
    """A sealer error stops pg_dump with no timeout line and is re-raised."""
    process = StalledDump(ends_on_term=True)
    _stalled(monkeypatch, process)

    def broken(stream, sink, *, recipient, kind):
        raise backup_sealing.SealError("synthetic")

    monkeypatch.setattr(backup, "seal", broken)
    with (
        caplog.at_level("WARNING", logger="parishkit.stewardship"),
        pytest.raises(backup_sealing.SealError, match="synthetic"),
    ):
        backup.dump_database(deployment, io.BytesIO(), recipient=None, seconds=60)
    assert process.signals == ["TERM"]
    assert not any(event["message"] == "task_timed_out" for event in _logged(caplog))


def test_a_timed_out_backup_run_writes_no_manifest(deployment, monkeypatch):
    """A run whose dump times out leaves no manifest and records nothing.

    Driven at the run_backup level with the fake pg_dump (no process starts),
    the dump's limit shortened to 50 ms: the sealed dump left behind is
    never trusted because the manifest, which names the files, is not there.
    """
    process = StalledDump(ends_on_term=True)
    _stalled(monkeypatch, process)  # also undoes the fixture's fakes
    _durable(monkeypatch)
    monkeypatch.setattr(backup, "database_version", lambda: None)
    real = backup.dump_database
    monkeypatch.setattr(
        backup,
        "dump_database",
        lambda configuration, sink, *, recipient, seconds: real(
            configuration, sink, recipient=recipient, seconds=0.05
        ),
    )
    records = []
    with pytest.raises(ConfigError, match="took too long"):
        backup.run_backup(
            deployment, migrations=MIGRATIONS, record=lambda **f: records.append(f)
        )
    (directory,) = deployment.paths["backups"].iterdir()
    assert not (directory / backup.MANIFEST).exists()
    assert not (directory / backup.FILES).exists()
    assert records == []


def test_the_outer_floor_names_every_wait_in_a_backup_run():
    """The floor adds the lock wait, the dump stop and both thread joins."""
    assert backup.BACKUP_RUN_MIN_OUTER_SECONDS == (
        backup.SCHEDULED_LOCK_SECONDS
        + backup.DUMP_SECONDS
        + 10  # child_stop.GRACE_SECONDS
        + 5  # child_stop.KILL_WAIT_SECONDS
        + 2 * backup.STREAM_WAIT_SECONDS
    )


def test_the_dump_limit_leaves_room_for_the_scheduled_runs():
    """Two hours: well inside the twelve hours between scheduled backups."""
    assert backup.DUMP_SECONDS == 2 * 60 * 60
    assert backup.DUMP_TIMEOUT in observability.TIMEOUT_LIMITS


BACKUP_LOGIN = "pk_stewardship_backup_worker"
BACKUP_ROW = (
    BACKUP_LOGIN,
    BACKUP_LOGIN,
    False,  # superuser
    True,  # bypasses row-level security, for pg_dump
    False,  # create database
    False,  # create role
    False,  # replication
    False,  # inherit
    "pg_read_all_data:true:false",
    False,  # another role is a member of the login
    False,  # the login owns an object
    False,  # the login has foreign-data wrapper or server USAGE
    False,  # the login has a parameter privilege
)


@pytest.mark.parametrize(
    "change, temporary, refusal",
    [
        ({}, False, None),
        ({0: "pk_stewardship_web", 1: "pk_stewardship_web"}, False, "not the backup"),
        ({1: "pk_stewardship_operator"}, False, "not its own session"),
        ({2: True}, False, ": superuser"),
        ({3: False}, False, "does not bypass row-level security"),
        ({7: True}, False, "inherits role authority"),
        (
            {8: "pg_read_all_data:true:false,pg_write_all_data:true:false"},
            False,
            "other than pg_read_all_data",
        ),
        ({8: None}, False, "other than pg_read_all_data"),
        ({9: True}, False, "another role is a member of the login"),
        ({10: True}, False, "the login owns an object"),
        ({11: True}, False, "the login has foreign-data USAGE"),
        ({12: True}, False, "the login has a parameter privilege"),
        ({}, True, "temporary-object authority"),
    ],
)
def test_the_backup_command_admits_only_its_own_login(
    monkeypatch, change, temporary, refusal
):
    """Exactly the backup login's attributes and membership, and no temp authority.

    A refusal names the check that failed.
    """
    from unittest.mock import MagicMock

    import django.db

    from parishkit.stewardship import backup_commands

    row = tuple(change.get(index, value) for index, value in enumerate(BACKUP_ROW))
    database = MagicMock()
    cursor = database.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [row, NO_EXCESS, (temporary,)]
    cursor.fetchall.return_value = [("public", "stewardship_backup_run", "INSERT")]
    monkeypatch.setattr(django.db, "connection", database)
    if refusal is None:
        backup_commands._admit_backup_identity()
    else:
        with pytest.raises(ConfigError, match=refusal):
            backup_commands._admit_backup_identity()


# excess_authority's row: definer EXECUTE, sequence, schema CREATE, database
# CREATE.
NO_EXCESS = (False, False, False, False)


@pytest.mark.parametrize(
    "writes, excess, refusal",
    [
        (
            [("public", "stewardship_family_campaign", "UPDATE")],
            NO_EXCESS,
            "UPDATE on public.stewardship_family_campaign",
        ),
        (
            [("public", "stewardship_backup_run", "DELETE")],
            NO_EXCESS,
            "DELETE on public.stewardship_backup_run",
        ),
        (
            [("other", "stewardship_backup_run", "INSERT")],
            NO_EXCESS,
            "INSERT on other.stewardship_backup_run",
        ),
        ([], (True, False, False, False), "EXECUTE on a definer routine"),
        ([], (False, True, False, False), "a sequence privilege"),
        ([], (False, False, True, False), "CREATE on a schema"),
        ([], (False, False, False, True), "CREATE on the database"),
    ],
)
def test_the_backup_command_refuses_grants_beyond_its_own(
    monkeypatch, writes, excess, refusal
):
    """A write it does not declare, or definer, sequence or CREATE authority,
    named in the refusal."""
    from unittest.mock import MagicMock

    import django.db

    from parishkit.stewardship import backup_commands

    database = MagicMock()
    cursor = database.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = [BACKUP_ROW, excess, (False,)]
    cursor.fetchall.return_value = writes
    monkeypatch.setattr(django.db, "connection", database)
    with pytest.raises(ConfigError, match=f"grants are excessive: {refusal}"):
        backup_commands._admit_backup_identity()


def quiet_logging(monkeypatch):
    """CLI unit tests keep no handler bound to a finished capture stream."""
    from parishkit.stewardship import backup_commands

    monkeypatch.setattr(backup_commands, "configure_logging", lambda: None)


def sealed_set(tmp_path, recipient, data=DUMP):
    """One sealed file of ``data`` for ``recipient``."""
    sealed = tmp_path / "set.sealed"
    with sealed.open("wb") as sink:
        backup_sealing.seal(
            io.BytesIO(data), sink, recipient=recipient, kind="database"
        )
    return sealed


def open_command(key, sealed, out, *extra):
    """Run backup-open; return its exit code."""
    argv = ["backup-open", "--key", str(key), "--input", str(sealed)]
    return main([*argv, "--destination", str(out), *extra])


def test_the_open_command_roundtrips_and_refuses_with_one_sentence(
    tmp_path, capsys, monkeypatch
):
    """backup-open opens a set with its key and never echoes inputs (#2548)."""
    quiet_logging(monkeypatch)
    key = tmp_path / "stewardship-backup.key"
    key.write_text(private_pem(private_key()))
    recipient = backup_sealing.parse_public_key(public_pem(private_key()))
    sealed = sealed_set(tmp_path, recipient)
    out = tmp_path / "set.pgdump"
    assert open_command(key, sealed, out) == 0
    opened_set = json.loads(capsys.readouterr().out)
    assert opened_set["kind"] == "database"
    # A successful open names the key, which the drill records as proof.
    assert opened_set["recipient_fingerprint"] == recipient.fingerprint
    assert out.read_bytes() == DUMP
    other = tmp_path / "other.key"
    other.write_text(private_pem(private_key(1)))
    bad = tmp_path / "bad.pgdump"
    assert open_command(other, sealed, bad) == 2
    captured = capsys.readouterr()
    assert captured.err == (
        "ERROR: The sealed backup is for the key with fingerprint "
        f"{recipient.fingerprint}, not this one.\n"
    )
    assert str(tmp_path) not in captured.err and not bad.exists()
    # A tampered set leaves no partial output either.
    data = bytearray(sealed.read_bytes())
    data[-3] ^= 1
    sealed.write_bytes(bytes(data))
    assert open_command(key, sealed, bad) == 2
    assert "failed authentication" in capsys.readouterr().err and not bad.exists()
    assert main(["backup", "--config", str(tmp_path / "private-config")]) == 2
    assert "private-config" not in capsys.readouterr().err


def test_the_open_command_reads_a_passphrase_only_from_a_file_or_prompt(
    tmp_path, capsys, monkeypatch
):
    """--passphrase-file's first line, or a prompt on a terminal; never echoed."""
    quiet_logging(monkeypatch)
    secret = b"correct horse battery staple"
    key = tmp_path / "stewardship-backup.key"
    key.write_text(private_pem(private_key(), secret))
    recipient = backup_sealing.parse_public_key(public_pem(private_key()))
    sealed = sealed_set(tmp_path, recipient)
    folder = tmp_path / "pass"
    folder.mkdir(mode=0o700)
    passphrase = folder / "passphrase"
    passphrase.write_bytes(secret + b"\r\nignored second line\n")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    # No terminal and no file: the sentence, and nothing made.
    assert open_command(key, sealed, tmp_path / "a") == 2
    err = capsys.readouterr().err
    assert err == (
        "ERROR: This private key has a passphrase: run with -it to be asked "
        "for it, or give --passphrase-file.\n"
    )
    assert not (tmp_path / "a").exists()
    assert (
        open_command(key, sealed, tmp_path / "b", "--passphrase-file", str(passphrase))
        == 0
    )
    assert (tmp_path / "b").read_bytes() == DUMP
    captured = capsys.readouterr()
    assert secret.decode() not in captured.out + captured.err
    passphrase.write_bytes(b"wrong\n")
    assert (
        open_command(key, sealed, tmp_path / "c", "--passphrase-file", str(passphrase))
        == 2
    )
    assert capsys.readouterr().err == (
        "ERROR: The passphrase does not open this private key.\n"
    )
    # A terminal prompts without echo.
    from parishkit.stewardship import backup_commands

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    asked = []
    monkeypatch.setattr("sys.stdin", Terminal(""))
    monkeypatch.setattr(
        backup_commands.getpass,
        "getpass",
        lambda prompt: asked.append(prompt) or secret.decode(),
    )
    assert open_command(key, sealed, tmp_path / "d") == 0
    assert asked == ["Passphrase for the private key: "]
    # A passphrase that is no text of the terminal's encoding is a wrong one,
    # and no error object that holds it goes any further.
    unreadable = "correct horse\udcff"
    monkeypatch.setattr(backup_commands.getpass, "getpass", lambda prompt: unreadable)
    with pytest.raises(backup_sealing.SealError) as caught:
        backup_commands._passphrase(None)()
    assert str(caught.value) == backup_sealing.WRONG_PASSPHRASE
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert open_command(key, sealed, tmp_path / "e") == 2
    captured = capsys.readouterr()
    assert captured.err == "ERROR: The passphrase does not open this private key.\n"
    assert "correct horse" not in captured.out
    assert not (tmp_path / "e").exists()
    # The command has no option that takes the passphrase itself.
    with pytest.raises(SystemExit):
        main(["backup-open", "--passphrase", "x"])


def test_the_key_check_command_admits_with_the_one_parser(
    tmp_path, capsys, monkeypatch
):
    """backup-key-check prints the fingerprint, or the list's message."""
    quiet_logging(monkeypatch)
    public = tmp_path / "stewardship-backup.pub"
    public.write_text(public_pem(private_key()))
    assert main(["backup-key-check", "--public-key", str(public)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "recipient_fingerprint": backup_sealing.parse_public_key(
            public_pem(private_key())
        ).fingerprint
    }
    for text, sentence in (
        (private_pem(private_key()), "This is a PRIVATE key."),
        (OLD_STORED_KEY + "\n", "This is a key in the old format"),
        ("junk", "This is not one whole public key."),
    ):
        public.write_text(text)
        assert main(["backup-key-check", "--public-key", str(public)]) == 2
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.startswith("ERROR: " + sentence)
        assert text.strip() not in captured.err
    # A file that cannot be read gets this sentence exactly: the switch's
    # host half tells it from a key that is not admitted by it (#2548).
    for unreadable in (tmp_path / "none", tmp_path):
        assert main(["backup-key-check", "--public-key", str(unreadable)]) == 2
        assert (
            capsys.readouterr().err
            == "ERROR: The backup public key file cannot be read.\n"
        )
    # It needs no configuration and takes no other option.
    with pytest.raises(SystemExit):
        main(["backup-key-check", "--config", str(public)])


def test_the_keygen_and_prove_commands_are_gone(capsys):
    """The pair is made and proved with openssl, never the image (#2548)."""
    for command in ("backup-keygen", "backup-prove"):
        with pytest.raises(SystemExit):
            main([command])
    capsys.readouterr()


def test_backups_include_hosted_files(deployment):
    """Hosted files (#346) live in the media tree, which every backup archives."""
    directory = deployment.paths["media"] / "hosted-files"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = "0123456789abcdef0123456789abcdef"
    (directory / name).write_bytes(b"%PDF-hosted")
    sink = io.BytesIO()
    archived(deployment, sink)
    with tarfile.open(fileobj=io.BytesIO(sink.getvalue())) as archive:
        member = archive.extractfile(f"media/hosted-files/{name}")
        assert member.read() == b"%PDF-hosted"
    assert backup.MAX_FILES_BYTES == 512 * 1024 * 1024


def test_a_configured_key_replaces_the_installed_file(deployment, tmp_path):
    """A set is sealed to the key an Administrator configured, when there is one."""
    (tmp_path / "configured").write_text(private_pem(private_key(1)))
    document = {
        "sections": {
            "integrations": [
                {
                    "values": {
                        "kind": "backup_key",
                        "settings": {"public_key": stored(private_key(1))},
                        "credential_fingerprint": None,
                    }
                }
            ]
        }
    }
    recipient = backup.recipient_from(document)
    assert backup.recipient_from({"sections": {}}) is None
    manifest = backup.run_backup(
        deployment,
        migrations=MIGRATIONS,
        record=lambda **facts: None,
        recipient=recipient,
    )
    assert manifest["recipient_fingerprint"] == recipient.fingerprint
    (directory,) = deployment.paths["backups"].iterdir()
    assert opened(directory / backup.DUMP, tmp_path / "configured")[3] == DUMP
    with pytest.raises(backup_sealing.SealError):
        opened(directory / backup.DUMP, tmp_path / "private")
    # No older form is admitted (#2548, "No older configured key"): an
    # X25519 line, or anything else, refuses the backup for its key.
    settings = document["sections"]["integrations"][0]["values"]["settings"]
    for damaged in (OLD_STORED_KEY, "x", stored(private_key(1))[:-4]):
        settings["public_key"] = damaged
        with pytest.raises(backup.BackupKeyUnusable):
            backup.recipient_from(document)


def _failed_open(tmp_path, capsys, monkeypatch, manifest):
    """Run backup-open on an unopenable set beside ``manifest``; return stderr."""
    from parishkit.stewardship import backup_commands

    monkeypatch.setattr(backup_commands, "configure_logging", lambda: None)
    sealed = sealed_set(
        tmp_path, backup_sealing.parse_public_key(public_pem(private_key()))
    )
    if manifest is not None:
        (tmp_path / "manifest.json").write_text(manifest)
    key = tmp_path / "operator.key"
    key.write_text(private_pem(private_key()))
    # A destination that exists already: not a refusal of the set itself, so
    # the generic line (with the release hint) is what the command prints.
    destination = tmp_path / "out"
    destination.write_bytes(b"")
    argv = ["backup-open", "--key", str(key), "--input", str(sealed)]
    assert main([*argv, "--destination", str(destination)]) == 2
    return capsys.readouterr().err


def test_open_refusal_names_the_sets_own_release_image(tmp_path, capsys, monkeypatch):
    """A set from another release is opened with that release's image (#1580).

    The hint goes with the generic refusal only: a set refused for its
    format gets its sentence and nothing more (#2548), since there is no
    backward compatibility.
    """
    manifest = json.dumps(
        {"application_version": "0.0.1", "image": "registry.example/app@sha256:ab12"}
    )
    err = _failed_open(tmp_path, capsys, monkeypatch, manifest)
    assert err.startswith("ERROR: the sealed backup could not be opened")
    assert "set's own release image" in err
    assert "release 0.0.1" in err and "registry.example/app@sha256:ab12" in err
    assert str(tmp_path) not in err


def test_open_refusal_without_a_usable_manifest_stays_generic(
    tmp_path, capsys, monkeypatch
):
    """No manifest, a same-release one or a hostile one adds no named release."""
    from parishkit.stewardship.version import VERSION

    err = _failed_open(tmp_path, capsys, monkeypatch, None)
    assert err.endswith(
        "use a new destination. A set is opened with that set's own release image.\n"
    )
    assert "taken by release" not in err
    same = json.dumps({"application_version": VERSION, "image": "x@sha256:1"})
    assert "taken by release" not in _failed_open(tmp_path, capsys, monkeypatch, same)
    hostile = json.dumps({"application_version": "1.0\nINJECT", "image": "x y"})
    assert "taken by release" not in _failed_open(
        tmp_path, capsys, monkeypatch, hostile
    )
    # A trailing newline must not slip past the shape check.
    trailing = json.dumps({"application_version": "0.0.1\n", "image": "a\n"})
    assert "taken by release" not in _failed_open(
        tmp_path, capsys, monkeypatch, trailing
    )
    # Absurd nesting raises RecursionError; the real refusal still shows.
    deep = "[" * 200000 + "]" * 200000
    err = _failed_open(tmp_path, capsys, monkeypatch, deep)
    assert "could not be opened" in err and "taken by release" not in err


def test_an_older_format_set_gets_one_sentence_even_beside_its_manifest(
    tmp_path, capsys, monkeypatch
):
    """PKBK1, and the unreleased RSA format: no hint, whatever the manifest."""
    quiet_logging(monkeypatch)
    key = tmp_path / "operator.key"
    key.write_text(private_pem(private_key()))
    (tmp_path / "manifest.json").write_text(
        json.dumps({"application_version": "0.0.1", "image": "x@sha256:ab12"})
    )
    for magic, sentence in (
        (
            b"PKBK1\n",
            "This backup was sealed in the older format, which this "
            "release cannot open.",
        ),
        (b"PKBK2\n", "This is not a sealed backup."),
    ):
        sealed = tmp_path / "set.sealed"
        sealed.write_bytes(magic + b"{}\n")
        assert open_command(key, sealed, tmp_path / "out") == 2
        assert capsys.readouterr().err == f"ERROR: {sentence}\n"
        assert not (tmp_path / "out").exists()


def test_a_file_that_is_no_sealed_backup_gets_its_own_sentence(
    tmp_path, capsys, monkeypatch
):
    """Not the magic: one sentence, no release hint (it quotes no data)."""
    quiet_logging(monkeypatch)
    key = tmp_path / "operator.key"
    key.write_text(private_pem(private_key()))
    sealed = tmp_path / "set.sealed"
    sealed.write_bytes(b"not a sealed file")
    (tmp_path / "manifest.json").write_text(
        json.dumps({"application_version": "0.0.1"})
    )
    assert open_command(key, sealed, tmp_path / "out") == 2
    assert capsys.readouterr().err == "ERROR: This is not a sealed backup.\n"


def test_the_manifest_carries_a_key_check_the_fixed_command_reads(deployment, tmp_path):
    """Decapsulating key_check with the kept private key gives key_check_code.

    The manifest keeps version 1, and its key_check line is the one the
    fixed sed expression extracts (operations "Manifest key check").
    """
    import re

    manifest = backup.run_backup(
        deployment, migrations=MIGRATIONS, record=lambda **facts: None
    )
    assert manifest["version"] == 1
    assert re.fullmatch(r"[A-Za-z0-9+/=]{2092}", manifest["key_check"])
    assert (
        proof_code(manifest["key_check"], private_key()) == manifest["key_check_code"]
    )
    (directory,) = deployment.paths["backups"].iterdir()
    text = (directory / backup.MANIFEST).read_text()
    # The command's sed expression, as a Python pattern, on each line.
    pattern = re.compile(r'^ *"key_check": "([A-Za-z0-9+/=]*)",*$')
    found = [m[1] for line in text.splitlines() if (m := pattern.match(line))]
    assert found == [manifest["key_check"]]
    assert len(text.encode()) < 64 * 1024


@pytest.mark.parametrize(
    "content",
    [None, OLD_STORED_KEY + "\n", "junk\n", "PRIVATE"],
)
def test_an_unusable_installed_key_refuses_before_writing_anything(deployment, content):
    """A missing file, an X25519 key or a damaged one: no set, no record."""
    key = RuntimeLayout(deployment).credential("backup_data")
    if content is None:
        key.unlink()
    else:
        key.write_text(content if content != "PRIVATE" else private_pem(private_key()))
    records = []
    with pytest.raises(backup.BackupKeyUnusable) as caught:
        backup.run_backup(
            deployment,
            migrations=MIGRATIONS,
            record=lambda **facts: records.append(facts),
        )
    assert caught.value.failure_kind == "backup_key_unusable"
    assert records == [] and list(deployment.paths["backups"].iterdir()) == []


def test_the_backup_command_prints_the_refusal_line_for_an_unusable_key(
    tmp_path, capsys, monkeypatch, caplog
):
    """Exit 2 with the fixed line, the category logged, the entry tried."""
    import logging

    from parishkit.stewardship import backup_commands

    quiet_logging(monkeypatch)
    tried = []

    def refuse(config, **options):
        raise backup.BackupKeyUnusable("no admitted key")

    monkeypatch.setattr(backup_commands, "_backup", refuse)
    monkeypatch.setattr(
        backup_commands, "record_key_unusable", lambda: tried.append(True)
    )
    with caplog.at_level(logging.ERROR):
        assert main(["backup", "--config", str(tmp_path / "x.json")]) == 2
    assert capsys.readouterr().err == backup_commands.KEY_UNUSABLE + "\n"
    assert backup_commands.KEY_UNUSABLE == (
        "ERROR: backup refused: the backup encryption key is missing or in the "
        "old format; install a new key as the backup runbook describes under "
        '"Installing the public key"'
    )
    assert tried == [True]
    assert any(
        getattr(record, "extra", {}).get("failure_kind") == "backup_key_unusable"
        for record in caplog.records
    )


def test_the_unusable_key_entry_is_best_effort(monkeypatch, caplog):
    """A refused or impossible write is logged and never raises."""
    import logging

    import django.db

    from parishkit.stewardship import backup_commands

    class Refusing:
        def cursor(self):
            raise django.db.DatabaseError("refused")

    monkeypatch.setattr(django.db, "connection", Refusing())
    monkeypatch.setattr(django.db.transaction, "atomic", lambda: _null())
    with caplog.at_level(logging.WARNING):
        assert backup_commands.record_key_unusable() is False


def _null():
    """A do-nothing context manager standing in for a transaction."""
    from contextlib import nullcontext

    return nullcontext()


# The upgrade lock (#3622): the backup command against the real startup
# interlock and the real lock on the configuration directory, the upgrade's
# host half and other backups stood in for by flocks of this process (each
# on its own open file, so they conflict as two processes' would), and the
# database and the set itself replaced. The host half's side is in
# test_upgrade_script.py (container-only).


def lock_free(path, mode):
    """Whether another process could take ``mode`` (``fcntl.LOCK_SH`` or
    ``LOCK_EX``) on ``path`` now, without waiting; let go at once."""
    import fcntl
    import os

    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)


def hold_upgrade_lock(deployment, mode):
    """Hold the upgrade lock as the host half (``LOCK_EX``) or another
    backup (``LOCK_SH``) does; return the descriptor to close."""
    import fcntl
    import os

    descriptor = os.open(deployment.paths["config"], os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
    return descriptor


@pytest.fixture
def backup_command(deployment, monkeypatch):
    """Run ``pk-stewardship backup`` (``--request`` for request mode) with
    the real interlock and upgrade lock and nothing else of the host's.

    Returns ``(run, seen)``: ``run(mode)`` gives the exit code, and ``seen``
    records what was called and which locks another process could take
    while the set was made and as the interlock was let go.
    """
    import fcntl

    from parishkit.stewardship import (
        backup_boundaries,
        backup_commands,
        backup_requests,
        operator_commands,
        runtime_database,
        startup_interlock,
    )

    config = deployment.paths["config"]
    interlock = RuntimeLayout(deployment).interlock
    seen = []
    quiet_logging(monkeypatch)
    monkeypatch.setattr(backup_commands, "load_deployment", lambda path: deployment)
    monkeypatch.setattr(backup_boundaries, "admit_backup_service", lambda c: None)
    monkeypatch.setattr(
        operator_commands,
        "configure_operator_database",
        lambda c: seen.append("database"),
    )
    monkeypatch.setattr(backup_requests, "waiting", object)
    monkeypatch.setattr(backup_commands, "_admit_backup_identity", lambda: None)
    monkeypatch.setattr(runtime_database, "require_backup_schema", lambda: None)
    monkeypatch.setattr(runtime_database, "require_current_schema", lambda: None)

    def run(configuration, *, wait, request_mode):
        """Make no set; note which locks another process could take."""
        seen.append(
            {
                "set": "scheduled" if wait else "request",
                "upgrade": lock_free(config, fcntl.LOCK_EX),
                "backup": lock_free(config, fcntl.LOCK_SH),
                "offline": lock_free(interlock, fcntl.LOCK_EX),
            }
        )
        manifest = {
            "database": {"plaintext_bytes": 1},
            "files": {"plaintext_bytes": 1},
            "recipient_fingerprint": "f" * 16,
        }
        recorded = {"recipient_changed": False, "manifest_digest": "d" * 64}
        return manifest, recorded, None, None

    class Watched(startup_interlock.StartupLease):
        """The real lease, noting whether the upgrade lock is still held as
        the interlock is let go."""

        def __exit__(self, *exception):
            seen.append({"released": lock_free(config, fcntl.LOCK_EX)})
            return super().__exit__(*exception)

    monkeypatch.setattr(backup_commands, "_run", run)
    monkeypatch.setattr(startup_interlock, "StartupLease", Watched)

    def command(mode):
        """One backup command in ``mode``; its exit code."""
        options = ["--request"] if mode == "request" else []
        return main(["backup", "--config", "unused", *options])

    return command, seen


def skipped(caplog):
    """The levels of the logged ``backup_skipped_upgrade`` lines."""
    return [
        record.levelname
        for record in caplog.records
        if getattr(record, "extra", {}).get("failure_kind") == "backup_skipped_upgrade"
    ]


@pytest.mark.parametrize("mode", ["scheduled", "request"])
def test_a_backup_holds_the_upgrade_lock_until_it_lets_the_interlock_go(
    backup_command, deployment, capsys, mode
):
    """Before, during or after an upgrade's host half, outside its hold: the
    backup runs, holding the upgrade lock shared from before the interlock
    until after it, so the host half's exclusive take waits for it (and,
    past its limit, abandons the upgrade before web stops). Another backup
    still shares the lock."""
    import fcntl

    command, seen = backup_command
    assert command(mode) == 0
    assert json.loads(capsys.readouterr().out)["backup_recorded"] is True
    # The database, then the set with the upgrade lock held shared (an
    # upgrade's exclusive take fails, another backup's shared one does not)
    # and the interlock held, then the interlock let go first.
    during = {"set": mode, "upgrade": False, "backup": True, "offline": False}
    assert seen == ["database", during, {"released": False}]
    # Both let go once the command has ended.
    assert lock_free(deployment.paths["config"], fcntl.LOCK_EX)
    assert lock_free(RuntimeLayout(deployment).interlock, fcntl.LOCK_EX)


@pytest.mark.parametrize("mode", ["scheduled", "request"])
def test_a_backup_runs_beside_another_backup_holding_the_lock(
    backup_command, deployment, mode
):
    """Backups share the upgrade lock: only an upgrade's exclusive hold stops one."""
    import fcntl
    import os

    command, seen = backup_command
    descriptor = hold_upgrade_lock(deployment, fcntl.LOCK_SH)
    try:
        assert command(mode) == 0
    finally:
        os.close(descriptor)
    assert any(isinstance(entry, dict) and "set" in entry for entry in seen)


@pytest.mark.parametrize("mode", ["scheduled", "request"])
def test_no_backup_starts_while_an_upgrade_holds_the_lock(
    backup_command, deployment, capsys, caplog, mode
):
    """From the upgrade's own backup to the end of its run (the off-site
    copy, web's stop, the offline work and between its commands): exit 0,
    nothing printed, the database and the interlock never touched. A
    scheduled run says at INFO that it skipped; a request stays silent and
    waiting, for a poll after the upgrade."""
    import fcntl
    import logging
    import os

    command, seen = backup_command
    descriptor = hold_upgrade_lock(deployment, fcntl.LOCK_EX)
    try:
        with caplog.at_level(logging.INFO):
            assert command(mode) == 0
        # The interlock stayed free for the offline step's own lease.
        assert lock_free(RuntimeLayout(deployment).interlock, fcntl.LOCK_EX)
    finally:
        os.close(descriptor)
    assert capsys.readouterr().out == ""
    assert seen == []
    assert skipped(caplog) == (["INFO"] if mode == "scheduled" else [])


@pytest.mark.parametrize("mode", ["scheduled", "request"])
@pytest.mark.parametrize("damage", ["missing", "link"])
def test_an_upgrade_lock_that_cannot_be_opened_refuses_the_backup(
    backup_command, deployment, tmp_path, capsys, mode, damage
):
    """A configuration directory that is gone, or a link, is never taken for
    a free lock: the generic refusal, exit 2, nothing else touched."""
    command, seen = backup_command
    config = deployment.paths["config"]
    moved = tmp_path / "config-elsewhere"
    config.rename(moved)
    if damage == "link":
        config.symlink_to(moved)
    assert command(mode) == 2
    assert "ERROR: backup refused or incomplete" in capsys.readouterr().err
    assert seen == []
