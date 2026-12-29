"""Off-site backup copies: recorded outcomes, access checks, alerts and the web."""

import hashlib
import json
import logging
import re
import time
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import backup_offsite, backup_probes, observability
from parishkit.stewardship.accounts import backup_destination, key_files
from parishkit.stewardship.accounts.backup_destination import (
    latest_probe,
    offsite_status,
    request_probe,
)
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.backup import set_started
from parishkit.stewardship.backup_drive import PROBE_WAIT, DriveFailure
from parishkit.stewardship.backup_offsite import CATCH_UP_SETS, SEALED_FILES
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import DeploymentProfile, ServiceRole
from parishkit.stewardship.jobs import backup_health
from parishkit.stewardship.jobs.backup_models import (
    BackupDriveProbe,
    BackupRun,
    BackupUpload,
)
from parishkit.stewardship.jobs.operational_content import IncidentKind
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.jobs.ownership import database_now

from ..drive_fakes import FakeDrive, write_sealed_set
from . import campaign_builders
from .auth_builders import signed_in
from .role_grants import target_login
from .task_logins import task_login, web_login
from .test_integration_views_postgresql import hidden, post

pytestmark = pytest.mark.django_db(transaction=True)
FOLDER = "1AbCdEfGhIjKlMnOpQrStUv"
LINK = f"https://drive.google.com/drive/folders/{FOLDER}"
URL = "/admin/system/integrations/backup/"


@pytest.fixture
def offsite(tmp_path, monkeypatch):
    """An off-site copier with one local set, a fake Drive and a fake key file."""
    backups = tmp_path / "backups"
    backups.mkdir(mode=0o700)
    directory = backups / "20260927T020000Z"
    directory.mkdir(mode=0o700)
    write_sealed_set(directory)
    drive = FakeDrive(FOLDER)
    target = [(FOLDER, "mail@example.org")]
    monkeypatch.setattr(backup_offsite, "DriveClient", lambda session, **options: drive)
    monkeypatch.setattr(backup_offsite, "set_tag", lambda: drive.tag)
    monkeypatch.setattr(key_files, "read_private", lambda path: b"key")
    return SimpleNamespace(
        configuration=SimpleNamespace(
            paths={"backups": backups},
            profile=DeploymentProfile.PRODUCTION,
            mail_redirect=None,
            target=target,
        ),
        drive=drive,
        target=target,
        directory=directory,
    )


def logged(caplog):
    """The structured fields of each formatted process-log line so far."""
    return [
        json.loads(observability.SafeJsonFormatter().format(record)).get("extra", {})
        for record in caplog.records
    ]


def newest_uncopied(backups, folder_id):
    """The newest ``CATCH_UP_SETS`` complete sets with no copy in this folder."""
    copied = set(
        BackupUpload.objects.filter(state="uploaded", folder_id=folder_id).values_list(
            "manifest_digest", flat=True
        )
    )
    return [
        (directory, digest, None)
        for directory in backup_offsite._complete_sets(backups)[-CATCH_UP_SETS:]
        if (digest := backup_offsite._digest(directory)) not in copied
    ]


def copy_offsite(configuration, *, session_factory, sleep, clock=time.monotonic):
    """One pass of the shared off-site copy, as the uploader's ``upload`` drives it.

    Since the contract release (#235) only the uploader copies. These tests
    keep exercising what its pass runs: ``backup_offsite._copy_sets`` under
    the host's copy lock, with its budgets, retries, outcome rows, alert and
    Drive retention, a "disabled" row once the destination is removed, and
    an "unexpected" row for any other failure. Its set selection
    (``uploader_pending``, which binds a set to its run row) is covered by
    test_uploader_upload_postgresql.py; here every one of the newest sets
    not yet copied is pending, so a test need not record a run row for each.
    """
    from parishkit.stewardship.observability import Event, emit_failure

    backups = configuration.paths["backups"]
    target = configuration.target[0]
    if target is None:
        if backup_offsite._newest_state() not in {None, "disabled"}:
            backup_offsite._record("disabled")
        return {"state": "not_configured"}
    folder_id, subject = target
    try:
        with backup_offsite._copy_lock(backups) as held:
            if not held:
                return {"state": "busy"}
            return backup_offsite._copy_sets(
                backups,
                configuration,
                folder_id,
                subject,
                session_factory=session_factory,
                sleep=sleep,
                clock=clock,
                deadline=clock() + backup_offsite.COPY_SECONDS,
                pending_sets=partial(newest_uncopied, backups, folder_id),
                key="google-workspace-key",
            )
    except Exception as error:
        emit_failure(error, event=Event.TASK_FAILED)
        return backup_offsite._failed(folder_id, None, None, "unexpected")


def copy(offsite):
    """Copy under the real uploader identity, never sleeping between retries.

    The copy closes its idle connection before uploading, so the test role
    must survive a reconnect.
    """
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True, reconnect=True):
        return copy_offsite(
            offsite.configuration,
            session_factory=lambda value, subject: None,
            sleep=lambda seconds: None,
        )


def observe():
    """Observe as the worker that runs the operational collection."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        backup_health.observe_backup_health()


def episode():
    """The open off-site failure episode, if any."""
    return OperationalIncident.objects.filter(
        kind=IncidentKind.BACKUP_OFFSITE_FAILED, resolved_at__isnull=True
    ).first()


def test_a_copy_is_recorded_once_and_the_rows_are_immutable(offsite):
    """The uploader's login records the copy; a second run uploads nothing."""
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert offsite.drive.sets() == [offsite.directory.name]
    row = BackupUpload.objects.get()
    assert (row.state, row.set_name, row.folder_id) == (
        "uploaded",
        offsite.directory.name,
        FOLDER,
    )
    assert len(row.manifest_digest) == 64
    assert copy(offsite) == {"state": "uploaded", "sets": 0}
    assert BackupUpload.objects.count() == 1
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True):
        with pytest.raises(DatabaseError), transaction.atomic():
            BackupUpload.objects.filter(pk=row.pk).update(state="failed")
        with pytest.raises(DatabaseError), transaction.atomic():
            BackupUpload.objects.filter(pk=row.pk).delete()
    status = offsite_status()
    assert status.kind == "uploaded" and status.set_name == offsite.directory.name


def other_session():
    """A second autocommit session, as a concurrent portal request arrives."""
    settings = connection.settings_dict
    return psycopg.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        dbname=settings["NAME"],
        autocommit=True,
    )


def test_a_slow_upload_holds_no_lock_the_portals_need(offsite, monkeypatch):
    """While a file is in flight, the copy holds no transaction or lock.

    A portal write takes the work-order lock and row locks; during the
    stubbed slow upload another session takes both at once, and the
    backup's own session has no open transaction and no advisory or
    stewardship-table lock.
    """
    seen = []
    upload = offsite.drive.upload

    def slow(path, name, parent, **kwargs):
        """Look at the database from inside the "network" call."""
        assert not connection.in_atomic_block
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            backend = cursor.fetchone()[0]
        with other_session() as other:
            held = other.execute(
                "SELECT count(*) FROM pg_locks l "
                "LEFT JOIN pg_class c ON c.oid = l.relation "
                "WHERE l.pid = %s AND (l.locktype = 'advisory' "
                "OR l.locktype = 'transactionid' "
                "OR c.relname LIKE 'stewardship_%%')",
                (backend,),
            ).fetchone()[0]
            idle = other.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE pid = %s AND state = 'idle in transaction'",
                (backend,),
            ).fetchone()[0]
            with other.transaction():
                taken = other.execute(
                    "SELECT pg_try_advisory_xact_lock(736220, 1)"
                ).fetchone()[0]
                other.execute(
                    "SELECT id FROM stewardship_backup_upload FOR UPDATE NOWAIT"
                ).fetchall()
            seen.append((held, idle, taken))
        return upload(path, name, parent, **kwargs)

    monkeypatch.setattr(offsite.drive, "upload", slow)
    assert copy(offsite)["state"] == "uploaded"
    assert seen and all(item == (0, 0, True) for item in seen)


def test_the_whole_copy_is_bounded_in_time(offsite, caplog):
    """Past the copy's deadline no set is started; the outcome is recorded."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    ticks = iter([0, backup_offsite.COPY_SECONDS + 1])
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True, reconnect=True):
        result = copy_offsite(
            offsite.configuration,
            session_factory=lambda value, subject: None,
            sleep=lambda seconds: None,
            clock=lambda: next(ticks),
        )
    assert result == {"state": "failed", "failure_kind": "unavailable"}
    assert offsite.drive.calls == []
    # The log tells the stopped copy from a Drive outage: what, limit, elapsed.
    [stopped] = [line for line in logged(caplog) if "timeout" in line]
    assert stopped["timeout"] == "drive_copy_budget"
    assert stopped["limit_seconds"] == backup_offsite.COPY_SECONDS
    assert stopped["elapsed_seconds"] == backup_offsite.COPY_SECONDS + 1
    # The uploader's login also records it durably (#293).
    entry = OperationalLog.objects.get(event="work_budget_reached")
    assert entry.level == "WARNING"
    assert entry.context == {
        "what": "drive_copy_budget",
        "limit_seconds": backup_offsite.COPY_SECONDS,
        "elapsed_seconds": backup_offsite.COPY_SECONDS + 1,
    }


class BudgetedDrive:
    """A minimal Drive HTTP API for a real ``DriveClient`` under a copy budget.

    Listings are empty, a folder is created, and each upload's body is read
    in small blocks while the clock advances, as requests reads a file body
    while sending it; the budget runs out part way through the first upload.
    """

    def __init__(self, now, *, block_seconds=3600):
        self.now = now
        self.block_seconds = block_seconds
        self.puts = 0

    def request(self, method, url, **kwargs):
        from parishkit.stewardship import backup_drive

        from ..test_backup_drive import FakeResponse

        if method == "PUT":
            self.puts += 1
            body, sent = kwargs["data"], b""
            while block := body.read(4):
                sent += block
                self.now[0] += self.block_seconds
            digest = hashlib.md5(sent, usedforsecurity=False).hexdigest()
            return FakeResponse(
                200,
                {"id": "file0123456", "size": str(len(sent)), "md5Checksum": digest},
            )
        if method == "POST" and url == backup_drive.UPLOAD:
            location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
            return FakeResponse(200, headers={"Location": location})
        if method == "POST":
            return FakeResponse(200, {"id": "folder0123456"})
        return FakeResponse(200, {"files": []})


def test_a_copy_stopped_by_its_budget_mid_upload_starts_nothing_more(
    offsite, monkeypatch
):
    """An upload the budget stopped ends the run: one row, no further sets.

    A real client stops sending when the budget runs out and writes the
    durable budget entry as the uploader's login; the run records that set only
    and never starts the next one (#357 review L5a).
    """
    from parishkit.stewardship import backup_drive

    new_set(offsite, "20260928T020000Z")
    now = [0]
    drive = BudgetedDrive(now)
    monkeypatch.setattr(backup_offsite, "DriveClient", backup_drive.DriveClient)
    monkeypatch.setattr(backup_offsite, "set_tag", lambda: "deployment-test")
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True, reconnect=True):
        result = copy_offsite(
            offsite.configuration,
            session_factory=lambda value, subject: drive,
            sleep=lambda seconds: None,
            clock=lambda: now[0],
        )
    assert result == {"state": "failed", "failure_kind": "unavailable"}
    assert drive.puts == 1
    row = BackupUpload.objects.get()
    assert (row.set_name, row.failure_kind) == (offsite.directory.name, "unavailable")
    entry = OperationalLog.objects.get(event="work_budget_reached")
    assert entry.context["what"] == "drive_copy_budget"
    assert entry.context["limit_seconds"] == backup_offsite.COPY_SECONDS
    assert entry.context["elapsed_seconds"] >= backup_offsite.COPY_SECONDS


def test_a_budget_spent_after_every_set_copied_logs_no_stop(offsite, monkeypatch):
    """Prune runs outside the copy budget (#357 review L4).

    Every set copied; the budget then ran out. Retention must not write a
    budget entry that reads like a stopped copy.
    """
    from parishkit.stewardship import backup_drive

    now = [0]
    drive = BudgetedDrive(now, block_seconds=0)
    original = drive.request

    def request(method, url, **kwargs):
        """The last upload finishes just as the budget runs out."""
        response = original(method, url, **kwargs)
        if drive.puts == len(SEALED_FILES):
            now[0] = backup_offsite.COPY_SECONDS + 60
        return response

    drive.request = request
    monkeypatch.setattr(backup_offsite, "DriveClient", backup_drive.DriveClient)
    monkeypatch.setattr(backup_offsite, "set_tag", lambda: "deployment-test")
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True, reconnect=True):
        result = copy_offsite(
            offsite.configuration,
            session_factory=lambda value, subject: drive,
            sleep=lambda seconds: None,
            clock=lambda: now[0],
        )
    assert result == {"state": "uploaded", "sets": 1}
    assert not OperationalLog.objects.filter(event="work_budget_reached").exists()


def test_a_retry_refused_by_the_budget_starts_nothing_more(offsite, caplog):
    """A retry that would start too late ends the run (#357 review L1).

    Some budget may be left, but not enough for the pause before a retry; the
    next set must not start with a few seconds to spare.
    """
    from parishkit.stewardship.backup_drive import DriveFailure

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    new_set(offsite, "20260928T020000Z")
    now = [0]

    def unavailable(*args, **kwargs):
        """Drive fails with seconds left: too few for the retry's pause."""
        now[0] = backup_offsite.COPY_SECONDS - 5
        raise DriveFailure("unavailable")

    offsite.drive.upload = unavailable
    with task_login(ServiceRole.BACKUP_UPLOADER, exact=True, reconnect=True):
        result = copy_offsite(
            offsite.configuration,
            session_factory=lambda value, subject: None,
            sleep=lambda seconds: None,
            clock=lambda: now[0],
        )
    assert result == {"state": "failed", "failure_kind": "unavailable"}
    assert offsite.drive.calls.count("create_folder") == 1
    assert BackupUpload.objects.get().set_name == offsite.directory.name
    assert [line["timeout"] for line in logged(caplog) if "timeout" in line] == [
        "drive_retry_budget"
    ]


def test_a_failed_copy_alerts_until_a_copy_succeeds(offsite, caplog):
    """A refused folder records a failure and opens a critical incident."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    offsite.drive.fail["create_folder"] = ["permission"]
    assert copy(offsite) == {"state": "failed", "failure_kind": "permission"}
    # The process log names the Drive category, not only that the copy failed.
    assert {
        "failure_kind": "backup_offsite_failed",
        "drive_failure": "permission",
    }.items() <= logged(caplog)[-1].items()
    assert BackupUpload.objects.get().failure_kind == "permission"
    with work_transaction():
        assert backup_health.needs_backup_observation()
    observe()
    opened = episode()
    assert opened is not None and opened.signal_level == "CRITICAL"
    assert offsite_status().kind == "failed"
    assert copy(offsite)["state"] == "uploaded"
    observe()
    assert episode() is None


def new_set(offsite, name):
    """Add one more complete local set and return its directory."""
    directory = offsite.directory.with_name(name)
    directory.mkdir(mode=0o700)
    return write_sealed_set(directory, name.encode())


def record_run(directory):
    """Record the completed backup run for one local set, as the backup does."""
    run = BackupRun.objects.create(
        started_at=set_started(directory.name),
        database_bytes=1,
        files_bytes=1,
        manifest_digest=backup_offsite._digest(directory),
        recipient_fingerprint="c" * 16,
        application_version="test",
    )
    run.refresh_from_db()
    return run


def test_a_copy_that_records_nothing_still_alerts(offsite):
    """A copy killed before recording an outcome is noticed after the grace.

    The newest row stays the previous "uploaded", so without this rule the
    pages would keep showing that success and nothing would alert.
    """
    assert copy(offsite)["state"] == "uploaded"
    # The next backup completes, but its copy dies before recording anything.
    newer = new_set(offsite, "20260928T020000Z")
    run = record_run(newer)
    grace = backup_health.OFFSITE_GRACE
    assert not backup_health.offsite_failing(run.completed_at + grace / 2)
    assert backup_health.offsite_failing(run.completed_at + grace * 2)
    # Once the next copy records that set's outcome, the silence is over.
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert not backup_health.offsite_failing(run.completed_at + grace * 2)


def test_a_newest_backup_without_any_copy_is_said_to_wait(offsite):
    """#4116: an update that goes back may leave the newest backup without its
    copy; the pages never say that it was copied, and the uploader makes it."""
    from parishkit.stewardship.uploader_commands import uploader_pending

    record_run(offsite.directory)
    assert copy(offsite)["state"] == "uploaded"
    copied = offsite_status()
    assert copied.kind == "uploaded"
    newer = new_set(offsite, "20260928T020000Z")
    record_run(newer)
    # As the site reads it: this role may not read every column.
    with task_login(ServiceRole.WEB, exact=True):
        status = offsite_status()
    assert (status.kind, status.at) == ("waiting", None)
    assert "not copied off-site yet" in str(status.message)
    assert (status.last_copy_at, status.folder_id) == (copied.last_copy_at, FOLDER)
    backups = offsite.configuration.paths["backups"]
    pending = [each[0] for each in uploader_pending(backups, FOLDER)]
    assert pending == [newer]
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert offsite_status().kind == "uploaded"


def configured_at(monkeypatch, instant):
    """Say the applied configuration naming the folder was prepared then."""
    monkeypatch.setattr(backup_health, "destination_configured_since", lambda: instant)


def test_a_first_copy_that_records_nothing_still_alerts(offsite, monkeypatch):
    """With no outcome at all yet, a silent first copy is noticed too (#324 M1).

    The Drive folder was configured for the first time and every copy since
    died before recording anything, so no row exists.
    """
    grace = backup_health.OFFSITE_GRACE
    run = record_run(offsite.directory)
    # Copies are off: a backup never copied is not a failure.
    configured_at(monkeypatch, None)
    assert not backup_health.offsite_failing(run.completed_at + grace * 2)
    # A backup taken before the folder was configured is not expected on Drive.
    configured_at(monkeypatch, run.completed_at + timedelta(seconds=1))
    assert not backup_health.offsite_failing(run.completed_at + grace * 2)
    # Within the grace the configuration is not even read.
    monkeypatch.setattr(
        backup_health,
        "destination_configured_since",
        lambda: pytest.fail("read the configuration too early"),
    )
    assert not backup_health.offsite_failing(run.completed_at + grace / 2)
    # One taken after it must record an outcome within the grace.
    configured_at(monkeypatch, run.completed_at - timedelta(hours=1))
    assert not backup_health.offsite_failing(run.completed_at + grace / 2)
    assert backup_health.offsite_failing(run.completed_at + grace * 2)
    with task_login(ServiceRole.WORKER, exact=True):
        assert backup_health.offsite_failing(run.completed_at + grace * 2)
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert not backup_health.offsite_failing(run.completed_at + grace * 2)


def test_a_reenabled_copy_that_records_nothing_still_alerts(offsite, monkeypatch):
    """Turned off and back on, a silent copy is noticed despite "disabled"."""
    grace = backup_health.OFFSITE_GRACE
    assert copy(offsite)["state"] == "uploaded"
    offsite.target[0] = None
    assert copy(offsite) == {"state": "not_configured"}
    # A backup while copies were off is not expected on Drive.
    off = record_run(new_set(offsite, "20260928T020000Z"))
    configured_at(monkeypatch, None)
    assert not backup_health.offsite_failing(off.completed_at + grace * 2)
    # Turned back on; the next backup's copy dies before recording anything.
    configured_at(monkeypatch, off.completed_at + timedelta(microseconds=1))
    assert not backup_health.offsite_failing(off.completed_at + grace * 2)
    run = record_run(new_set(offsite, "20260929T020000Z"))
    assert BackupUpload.objects.order_by("-created_at").first().state == "disabled"
    assert not backup_health.offsite_failing(run.completed_at + grace / 2)
    assert backup_health.offsite_failing(run.completed_at + grace * 2)


def test_a_catch_up_killed_during_the_newest_set_still_alerts(offsite, monkeypatch):
    """An older set copied in the same run does not hide the newest one.

    Two sets are pending; the first uploads and records its row, then the
    process dies uploading the second. The newest row is a fresh "uploaded",
    but it names the older set, so the newest backup still counts as failing.
    """
    newest = new_set(offsite, "20260928T020000Z")
    run = record_run(newest)
    upload = offsite.drive.upload
    sent = []

    def killed(path, name, parent, **kwargs):
        """The process stops (e.g. the container is killed) mid-upload.

        The files arrive as open descriptors (#235), so the newest set's
        first file is told by count: the older set's three come first.
        """
        if len(sent) == len(SEALED_FILES):
            raise SystemExit(137)
        sent.append(name)
        return upload(path, name, parent, **kwargs)

    monkeypatch.setattr(offsite.drive, "upload", killed)
    with pytest.raises(SystemExit):
        copy(offsite)
    rows = BackupUpload.objects.values_list("state", "set_name")
    assert list(rows) == [("uploaded", offsite.directory.name)]
    grace = backup_health.OFFSITE_GRACE
    assert backup_health.offsite_failing(run.completed_at + grace * 2)
    # Nor does the page say that the newest was copied (#4116).
    assert offsite_status().kind == "waiting"


def test_an_unexpected_failure_is_still_recorded_and_alerted(offsite, monkeypatch):
    """A failure outside the Drive categories records a row and alerts."""

    def broken(*args, **kwargs):
        raise ValueError("malformed provider reply")

    monkeypatch.setattr(offsite.drive, "upload", broken)
    assert copy(offsite) == {"state": "failed", "failure_kind": "unexpected"}
    assert BackupUpload.objects.get().failure_kind == "unexpected"
    observe()
    assert episode() is not None


def test_transient_failures_are_retried_then_recorded(offsite):
    """Unavailable Drive is retried; only the last failure is recorded."""
    offsite.drive.fail["create_folder"] = ["unavailable"] * 3
    assert copy(offsite)["failure_kind"] == "unavailable"
    assert offsite.drive.calls.count("create_folder") == 3
    offsite.drive.fail["create_folder"] = ["unavailable"]
    assert copy(offsite)["state"] == "uploaded"


def test_a_failure_of_one_set_does_not_hold_back_the_newer_ones(offsite, caplog):
    """A damaged older set is recorded as failed and the newest still copies.

    Before, the first failure ended the run, so a set that could never copy
    blocked every newer set until it left the catch-up window.
    """
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    (offsite.directory / SEALED_FILES[0]).write_bytes(b"damaged on disk")
    newest = new_set(offsite, "20260928T020000Z")
    assert copy(offsite) == {
        "state": "failed",
        "failure_kind": "verification",
        "sets": 1,
    }
    assert offsite.drive.sets() == [newest.name]
    rows = BackupUpload.objects.order_by("created_at").values_list(
        "state", "set_name", "failure_kind"
    )
    assert list(rows) == [
        ("failed", offsite.directory.name, "verification"),
        ("uploaded", newest.name, None),
    ]
    assert ("backup_set_mismatch", None) in {
        (line.get("failure_kind"), line.get("drive_failure")) for line in logged(caplog)
    }
    # The newest set's success does not hide the older one (#357 review M1):
    # the page names it and the off-site alert opens.
    status = offsite_status()
    assert status.kind == "failed" and offsite.directory.name in str(status.message)
    assert status.set_name == newest.name
    observe()
    assert episode() is not None


def test_a_damaged_set_keeps_alerting_across_runs_until_it_copies(offsite):
    """Each run copies its own new set; the damaged one keeps the alert open.

    A backup makes a new set and then copies, so every run sees the damaged
    older set fail and its own new set succeed. Only a good copy of the
    damaged set (or its leaving the catch-up window) resolves the alert.
    """
    damaged = offsite.directory / SEALED_FILES[0]
    original = damaged.read_bytes()
    damaged.write_bytes(b"damaged on disk")
    new_set(offsite, "20260928T020000Z")
    assert copy(offsite)["state"] == "failed"
    observe()
    opened = episode()
    assert opened is not None
    later = new_set(offsite, "20260928T140000Z")
    assert copy(offsite) == {
        "state": "failed",
        "failure_kind": "verification",
        "sets": 1,
    }
    assert BackupUpload.objects.order_by("-created_at").first().set_name == later.name
    observe()
    assert episode().pk == opened.pk
    assert offsite_status().kind == "failed"
    # The disk is repaired: the next run copies the set and the alert resolves.
    damaged.write_bytes(original)
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    observe()
    assert episode() is None
    assert offsite_status().kind == "uploaded"


def test_a_damaged_set_ages_out_of_the_alert_after_three_newer_sets(offsite):
    """A never-repaired set stops alerting once three newer sets have outcomes.

    The copy stops retrying it when it leaves the three newest local sets,
    and the alert's window (``failed_recent_set``) matches that.
    """
    from parishkit.stewardship.jobs.backup_models import failed_recent_set

    (offsite.directory / SEALED_FILES[0]).write_bytes(b"damaged on disk")
    for name in ("20260928T020000Z", "20260928T140000Z"):
        new_set(offsite, name)
        assert copy(offsite)["failure_kind"] == "verification"
        assert failed_recent_set().set_name == offsite.directory.name
        observe()
        assert episode() is not None
    new_set(offsite, "20260929T020000Z")
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert failed_recent_set() is None
    assert offsite_status().kind == "uploaded"
    observe()
    assert episode() is None


def test_two_failing_sets_in_the_window_name_the_newer_one(offsite):
    """With two damaged sets, the page names the newer of them."""
    from parishkit.stewardship.jobs.backup_models import failed_recent_set

    (offsite.directory / SEALED_FILES[0]).write_bytes(b"damaged on disk")
    newer = new_set(offsite, "20260928T020000Z")
    (newer / SEALED_FILES[0]).write_bytes(b"damaged too")
    newest = new_set(offsite, "20260928T140000Z")
    assert copy(offsite) == {
        "state": "failed",
        "failure_kind": "verification",
        "sets": 1,
    }
    assert offsite.drive.sets() == [newest.name]
    assert failed_recent_set().set_name == newer.name
    status = offsite_status()
    assert status.kind == "failed" and newer.name in str(status.message)
    assert offsite.directory.name not in str(status.message)


def test_a_configuration_failure_stops_the_whole_copy(offsite):
    """A refused folder would refuse every set alike, so the run stops."""
    new_set(offsite, "20260928T020000Z")
    offsite.drive.fail["create_folder"] = ["permission"]
    assert copy(offsite) == {"state": "failed", "failure_kind": "permission"}
    assert offsite.drive.calls.count("create_folder") == 1
    assert BackupUpload.objects.get().failure_kind == "permission"


def test_removing_the_destination_records_that_copies_stopped(offsite):
    """A deliberate turn-off clears an old failure without repeating rows."""
    offsite.drive.fail["create_folder"] = ["permission"]
    copy(offsite)
    offsite.target[0] = None
    assert copy(offsite) == {"state": "not_configured"}
    assert copy(offsite) == {"state": "not_configured"}
    states = BackupUpload.objects.order_by("created_at").values_list("state", flat=True)
    assert list(states) == ["failed", "disabled"]
    assert offsite_status().kind == "disabled"
    observe()
    assert episode() is None


def test_the_installer_answers_access_checks(workspace, monkeypatch):
    """The Workspace installer login completes checks; the guard keeps them final."""
    drive = FakeDrive(FOLDER)
    monkeypatch.setattr(key_files, "read_private", lambda path: b"key")
    actor = uuid4()
    first = request_probe(actor, FOLDER, "mail@example.org")
    missing = request_probe(actor, "0MissingFolder123", "mail@example.org")
    broken = request_probe(actor, FOLDER, "mail@example.org")
    calls = []

    def client(session, request_seconds):
        """The third check's Drive reply is malformed."""
        assert request_seconds == backup_probes.PROBE_REQUEST_SECONDS
        calls.append(session)
        if len(calls) == 3:
            raise ValueError("malformed provider reply")
        return drive

    with transaction.atomic():
        assert latest_probe(actor, database_now()).kind == "pending"
    monkeypatch.setattr(backup_probes, "DriveClient", client)
    with target_login("google_workspace"):
        # The idle loop's lock-free check (#639) sees waiting checks.
        assert backup_probes.has_pending()
        # One check per installer pass, so a hung Drive cannot hold one pass
        # past the installer's heartbeat limit.
        for _ in range(3):
            assert (
                backup_probes.run_pending_probes(
                    "unused",
                    profile=DeploymentProfile.PRODUCTION,
                    session_factory=lambda value, subject: None,
                )
                == 1
            )
        assert (
            backup_probes.run_pending_probes(
                "unused",
                profile=DeploymentProfile.PRODUCTION,
                session_factory=lambda value, subject: None,
            )
            == 0
        )
        assert not backup_probes.has_pending()
    for row in (first, missing, broken):
        row.refresh_from_db()
    assert (broken.state, broken.failure_kind) == ("failed", "unexpected")
    assert first.state == "succeeded" and first.completed_at is not None
    assert (missing.state, missing.failure_kind) == ("failed", "not_found")
    with pytest.raises(DatabaseError), transaction.atomic():
        BackupDriveProbe.objects.filter(pk=first.pk).update(state="failed")
    with pytest.raises(DatabaseError), transaction.atomic():
        BackupDriveProbe.objects.filter(pk=first.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        BackupDriveProbe.objects.create(
            requested_by_id=actor,
            folder_id=FOLDER,
            subject="mail@example.org",
            state="succeeded",
        )


@pytest.fixture
def workspace(monkeypatch, request):
    """An applied configuration that already sends mail through Workspace."""
    original = campaign_builders.configuration_document

    def document():
        value = original()
        value["sections"]["integrations"].append(
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "google_workspace",
                    "settings": {"delegated_email": "mail@example.org"},
                    "credential_fingerprint": "b" * 64,
                },
            }
        )
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    request.getfixturevalue("google")
    return request.getfixturevalue("auth_service")


def database_now_sql():
    """The database's current time, read in its own transaction."""
    with transaction.atomic():
        return database_now()


def apply(store, response):
    """Install the queued configuration change the web just recorded."""
    assert response.status_code == 302, response.content
    row = ConfigurationChangeRequest.objects.get(
        pk=response["Location"].rstrip("/").rsplit("/", 1)[-1]
    )
    result = install_request(store, request_id=row.pk, correlation_id=uuid4())
    assert result.state == "applied"


def backups(store):
    """The applied backup integration settings, if any."""
    return [
        item["values"]
        for item in store.active().document()["sections"]["integrations"]
        if item["values"]["kind"] == "backup"
    ]


def backup_state(browser):
    """Off-site backups' state on the Integrations list (#3419), read with
    the web's own database grants."""
    with web_login():
        response = browser.get("/admin/system/integrations/")
    assert response.status_code == 200, response.content
    html = response.content.decode()
    row = html[html.index("Off-site backups (Google Drive)") :]
    return re.search(r'data-state-badge="(\w+)"', row)[1]


def test_admin_sets_tests_and_removes_the_drive_folder(workspace):
    """The Backups page adds the folder, queues a check, and turns copies off."""
    store = workspace.store
    browser, _ = signed_in()
    # Home no longer invites the setup (#1673): System health's Backups
    # panel and the Integrations list do.
    assert b"Off-site backups are not set up" not in browser.get("/admin/").content
    # The Integrations list links to the setup page even before it's set up.
    index = browser.get("/admin/system/integrations/").content
    assert b"Off-site backups (Google Drive)" in index
    assert backup_state(browser) == "unset"
    assert f'href="{URL}">Set up off-site backups</a>'.encode() in index
    page = browser.get(URL)
    assert page.status_code == 200
    assert b"Google Drive folder link" in page.content
    assert b"https://www.googleapis.com/auth/drive" in page.content
    response = post(
        browser,
        URL,
        {"action": "test", "target": f"{LINK}?usp=sharing"},
    )
    assert response.status_code == 302
    probe = BackupDriveProbe.objects.get()
    assert (probe.folder_id, probe.subject) == (FOLDER, "mail@example.org")
    status = browser.get(URL + "status/")
    assert status.status_code == 200 and b"Checking access" in status.content
    # After Test access, the tested folder stays in the field for Save, and
    # once the check has settled its result links to it (#4219).
    tested = browser.get(URL).content
    assert f'value="{LINK}"'.encode() in tested
    assert b"Checking access" in tested and b"Open the tested folder" not in tested
    # Save's change gate compares with the saved (here, no) folder, so the
    # tested one drawn in the field can be saved as it is (#1330).
    (field,) = re.findall(rb'<input[^>]*name="target"[^>]*>', tested)
    assert b'data-saved-value=""' in field
    assert b'data-require-change="base_digest"' in tested
    BackupDriveProbe.objects.filter(pk=probe.pk).update(
        state="failed", failure_kind="permission", completed_at=database_now_sql()
    )
    failed = browser.get(URL).content
    assert f'value="{LINK}"'.encode() in failed
    assert f'<a href="{LINK}"'.encode() in failed
    assert b"Open the tested folder" in failed
    assert b"Test access:" in failed
    # A link that isn't a Drive folder is refused at the field, as Save
    # refuses it (#1330), and nothing is queued.
    invalid = post(browser, URL, {"action": "test", "target": "x"})
    assert invalid.status_code == 400
    assert b"Enter a link to a folder on drive.google.com." in invalid.content
    assert b'aria-invalid="true"' in invalid.content
    assert BackupDriveProbe.objects.count() == 1
    setup = post(
        browser,
        URL,
        {
            "action": "preview",
            "base_digest": store.active().digest,
            "target": f"{LINK}?usp=sharing",
        },
    )
    # Setting the folder up is a confirmation in the review dialog (#750).
    assert b'data-review-title="Turn on off-site copies?"' in setup.content
    assert b"each backup is also copied to this Google Drive folder" in setup.content
    preview = hidden(setup, "preview")
    apply(store, post(browser, URL, {"action": "confirm", "preview": preview}))
    # The scheduler's alert sees the folder as configured from now on.
    with task_login(ServiceRole.WORKER, exact=True), transaction.atomic():
        assert backup_health.destination_configured_since() is not None
    # Saving the tested folder clears the earlier Test access result.
    assert b"Test access:" not in browser.get(URL).content
    assert backups(store) == [
        {
            "kind": "backup",
            "settings": {"target": LINK},
            "credential_fingerprint": None,
        }
    ]
    # The list calls the folder configured only once a backup was copied
    # there, and never while a copy has failed (#3419).
    assert backup_state(browser) == "unused"
    BackupUpload.objects.create(
        state="failed",
        set_name="20260927T020000Z",
        manifest_digest="a" * 64,
        folder_id=FOLDER,
        failure_kind="not_found",
    )
    assert backup_state(browser) == "attention"
    BackupUpload.objects.create(
        state="uploaded",
        set_name="20260927T020000Z",
        manifest_digest="a" * 64,
        folder_id=FOLDER,
    )
    assert backup_state(browser) == "configured"
    # Home no longer shows the off-site line (#1673); System health's
    # Backups panel does.
    home = browser.get("/admin/")
    assert home.status_code == 200 and b"Off-site backups:" not in home.content
    index = browser.get("/admin/system/integrations/").content
    assert f'href="{URL}">Change</a>'.encode() in index
    assert b"copied to Google Drive" in browser.get(URL).content
    removal = post(browser, URL, {"action": "remove"})
    # Turning it off is a confirmation in the review dialog too (#750).
    assert b'data-review-title="Turn off off-site copies?"' in removal.content
    assert b'data-review-done="Off-site copies turned off."' in removal.content
    preview = hidden(removal, "preview")
    apply(store, post(browser, URL, {"action": "confirm", "preview": preview}))
    assert backups(store) == []
    with task_login(ServiceRole.WORKER, exact=True), transaction.atomic():
        assert backup_health.destination_configured_since() is None
    # Setting the folder up again reuses its stable record identity (#307).
    preview = hidden(
        post(
            browser,
            URL,
            {
                "action": "preview",
                "base_digest": store.active().digest,
                "target": LINK,
            },
        ),
        "preview",
    )
    apply(store, post(browser, URL, {"action": "confirm", "preview": preview}))
    assert backups(store) == [
        {
            "kind": "backup",
            "settings": {"target": LINK},
            "credential_fingerprint": None,
        }
    ]


def test_a_check_that_waited_too_long_closes_unanswered(workspace, monkeypatch, caplog):
    """The installer never runs a stale check; the page already said so."""
    from datetime import timedelta

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    monkeypatch.setattr(backup_probes, "PROBE_WAIT", timedelta(0))
    monkeypatch.setattr(
        backup_probes, "DriveClient", lambda session: pytest.fail("contacted Drive")
    )
    actor = uuid4()
    row = request_probe(actor, FOLDER, "mail@example.org")
    checks = []
    with target_login("google_workspace"):
        assert (
            backup_probes.run_pending_probes(
                "unused",
                profile=DeploymentProfile.PRODUCTION,
                check=lambda: checks.append(1),
            )
            == 1
        )
    assert checks == [1]
    row.refresh_from_db()
    assert (row.state, row.failure_kind) == ("failed", "unanswered")
    # Closing it at its limit is logged with the limit and how long it waited.
    [closed] = [line for line in logged(caplog) if "timeout" in line]
    assert closed["timeout"] == "drive_probe_wait"
    assert closed["limit_seconds"] == 0 and closed["elapsed_seconds"] >= 0
    with transaction.atomic():
        assert latest_probe(actor, database_now()).kind == "unanswered"


def insert_probe(subject):
    """Insert one access check as the real web login; return any SQL error."""
    try:
        with task_login(ServiceRole.WEB, exact=True), transaction.atomic():
            BackupDriveProbe.objects.create(
                requested_by_id=uuid4(), folder_id=FOLDER, subject=subject
            )
    except DatabaseError as error:
        return error.__cause__.sqlstate
    return None


def test_a_check_may_only_name_the_applied_workspace_mailbox(workspace):
    """The web cannot make the installer impersonate another domain user."""
    assert insert_probe("mail@example.org") is None
    assert insert_probe("someone.else@example.org") == "23514"
    assert insert_probe("MAIL@example.org") == "23514"
    row = BackupDriveProbe.objects.get(subject="mail@example.org")
    with pytest.raises(DatabaseError), transaction.atomic():
        BackupDriveProbe.objects.filter(pk=row.pk).update(
            subject="someone.else@example.org"
        )


def test_a_check_queued_across_a_workspace_change_is_a_stale_page(workspace):
    """The guard's refusal after a concurrent re-configuration says "reload".

    The page named the mailbox user it had read; the applied one changed
    before the insert, so the refusal is a stale page, not an outage.
    """
    from parishkit.stewardship.storage import StaleRecordError

    with task_login(ServiceRole.WEB, exact=True):
        with pytest.raises(StaleRecordError):
            request_probe(uuid4(), FOLDER, "old.mailbox@example.org")
        assert request_probe(uuid4(), FOLDER, "mail@example.org").state == "pending"


@pytest.fixture
def destination(monkeypatch, request):
    """``workspace`` with the off-site backup folder applied as well."""
    original = campaign_builders.configuration_document

    def document():
        value = original()
        value["sections"]["integrations"].append(
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "backup",
                    "settings": {"target": LINK},
                    "credential_fingerprint": None,
                },
            }
        )
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    return request.getfixturevalue("workspace")


def read_destination():
    """Call the backup destination definer as the current session; or its SQLSTATE."""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT * FROM stewardship_backup_destination_v1()")
            return cursor.fetchone()
    except DatabaseError as error:
        return error.__cause__.sqlstate


def test_only_the_workspace_installer_reads_the_backup_destination(destination):
    """The definer answers the installer, with just the two settings (#269).

    The off-site uploader (#235) is the one other login the registry grants
    it (0193's caller check admits it; see the uploader tests below). Every
    other runtime login lacks EXECUTE, and a login granted EXECUTE by
    mistake is still refused by the definer's own caller check.
    """
    from parishkit.stewardship.runtime_grants import (
        BACKUP_DESTINATION_FUNCTION,
        runtime_functions,
    )
    from parishkit.stewardship.runtime_identities import database_identities

    granted = {
        sql_name
        for _, sql_name, role, target in database_identities()
        if role is not ServiceRole.MIGRATION
        and BACKUP_DESTINATION_FUNCTION in runtime_functions(role, target=target)
    }
    assert granted == {
        "pk_stewardship_credential_google_workspace",
        "pk_stewardship_backup_uploader",
    }
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_function_privilege('public', "
            "'public.stewardship_backup_destination_v1()', 'EXECUTE')"
        )
        assert cursor.fetchone() == (False,)
    with target_login("google_workspace"):
        assert read_destination() == (LINK, "mail@example.org")
        assert backup_probes.applied_mailbox() == "mail@example.org"

    def refused():
        """This session's login holds no EXECUTE and is refused (42501)."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT has_function_privilege(session_user, "
                "'public.stewardship_backup_destination_v1()', 'EXECUTE')"
            )
            assert cursor.fetchone() == (False,)
        assert read_destination() == "42501"

    for service in (ServiceRole.WEB, ServiceRole.WORKER, ServiceRole.BACKUP_WORKER):
        with task_login(service, exact=True):
            refused()
    with target_login("parishsoft"):
        refused()
    stray = "test_destination_" + uuid4().hex
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{stray}" LOGIN NOINHERIT')
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION public.stewardship_backup_destination_v1() "
            f'TO "{stray}"'
        )
        cursor.execute(f'SET SESSION AUTHORIZATION "{stray}"')
    try:
        assert read_destination() == "42501"
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f'DROP OWNED BY "{stray}"')
            cursor.execute(f'DROP ROLE "{stray}"')


def test_the_destination_is_empty_without_applied_settings():
    """No applied Workspace or backup settings read as NULLs, not an error."""
    with target_login("google_workspace"):
        assert read_destination() == (None, None)
        assert backup_probes.applied_mailbox() is None


def queued_before_a_change(actor, subject):
    """A pending check for ``subject``, as if queued before the user changed.

    The insert guard admits only the applied user, so the row is written
    with triggers off (the superuser's replica mode), which is the state a
    check queued just before an Administrator changed the user is left in.
    """
    with connection.cursor() as cursor:
        cursor.execute("SET session_replication_role = replica")
        try:
            row = BackupDriveProbe.objects.create(
                requested_by_id=actor, folder_id=FOLDER, subject=subject
            )
        finally:
            cursor.execute("SET session_replication_role = DEFAULT")
    return row


def test_a_check_queued_for_a_changed_user_closes_without_drive(workspace, monkeypatch):
    """The installer never impersonates a user that is no longer applied (#269)."""
    monkeypatch.setattr(
        backup_probes, "DriveClient", lambda *a, **k: pytest.fail("contacted Drive")
    )
    monkeypatch.setattr(
        key_files, "read_private", lambda path: pytest.fail("read the key")
    )
    actor = uuid4()
    row = queued_before_a_change(actor, "old.mailbox@example.org")
    with target_login("google_workspace"):
        assert (
            backup_probes.run_pending_probes(
                "unused",
                profile=DeploymentProfile.PRODUCTION,
                session_factory=lambda value, subject: pytest.fail(subject),
            )
            == 1
        )
        assert not backup_probes.has_pending()
    row.refresh_from_db()
    assert (row.state, row.failure_kind) == ("failed", "settings_changed")
    assert row.completed_at is not None
    with transaction.atomic():
        status = latest_probe(actor, database_now())
    assert status.kind == "failed"
    assert str(status.message) == DriveFailure("settings_changed").message


RECHECK_SQL = (
    Path(backup_probes.__file__).with_name("schema")
    / "migrations"
    / "0176_backup_probe_recheck.sql"
).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "broken",
    [
        "GRANT EXECUTE ON FUNCTION public.stewardship_backup_destination_v1() "
        "TO PUBLIC",
        "ALTER FUNCTION public.stewardship_backup_destination_v1() SECURITY INVOKER",
        "ALTER TABLE public.stewardship_backup_drive_probe "
        "DROP CONSTRAINT backup_probe_failure_kind",
        "DROP FUNCTION public.stewardship_backup_destination_v1()",
        # The CHECK as it was before 0176, without settings_changed.
        "ALTER TABLE public.stewardship_backup_drive_probe "
        "DROP CONSTRAINT backup_probe_failure_kind; "
        "ALTER TABLE public.stewardship_backup_drive_probe "
        "ADD CONSTRAINT backup_probe_failure_kind CHECK "
        "(failure_kind IS NULL OR failure_kind IN ('authorization', "
        "'api_disabled', 'not_found', 'permission', 'not_folder', "
        "'credential', 'verification', 'unavailable', 'unexpected', "
        "'unanswered'))",
    ],
)
def test_the_recheck_migration_refuses_a_partial_install(broken):
    """0176's closing DO block raises unless the definer and CHECK are as declared."""
    check = RECHECK_SQL[RECHECK_SQL.index("DO $check$") :]
    with connection.cursor() as cursor:
        cursor.execute(check)
        with pytest.raises(DatabaseError, match="0176"), transaction.atomic():
            cursor.execute(broken)
            cursor.execute(check)


# The dedicated off-site uploader's login (#235). Frozen file 0193 names it
# in the destination definer's caller check and the log writer's timeout
# clause; the expand release's database-grants creates it and grants it
# from the registry (test_uploader_grants_postgresql.py). These tests make
# it themselves with only the grants each needs.
UPLOADER = "pk_stewardship_backup_uploader"
MIGRATION_FILES = Path(backup_probes.__file__).with_name("schema") / "migrations"
PREPARATION_SQL = (MIGRATION_FILES / "0193_backup_uploader_preparation.sql").read_text(
    encoding="utf-8"
)
PREPARATION_CHECK = PREPARATION_SQL[PREPARATION_SQL.index("DO $check$") :]


@contextmanager
def uploader_login(*grants):
    """Act as the future uploader login, made here with only ``grants``.

    Each grant is a statement with ``{role}`` for the quoted login name, so
    a test grants exactly what it needs, as the later release's registry
    will. The login and everything granted to it are dropped afterwards.
    """
    role = f'"{UPLOADER}"'
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {role} LOGIN NOINHERIT")
        for grant in grants:
            cursor.execute(grant.format(role=role))
        cursor.execute(f"SET SESSION AUTHORIZATION {role}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f"DROP OWNED BY {role}")
            cursor.execute(f"DROP ROLE {role}")


def test_the_uploader_login_is_an_identity_of_this_release():
    """The registry names it; the test database itself has no such role."""
    from parishkit.stewardship.runtime_identities import database_identities

    assert UPLOADER in {sql_name for _, sql_name, _, _ in database_identities()}
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", [UPLOADER])
        assert cursor.fetchone() is None


def test_the_destination_also_answers_the_uploader_once_granted(destination):
    """0193's caller check admits the uploader; EXECUTE still gates it (#235).

    The installer keeps reading the destination exactly as before. The
    uploader's login without EXECUTE is refused by the privilege check, and
    with it (as the later release's registry grants it) reads the same two
    settings.
    """
    with target_login("google_workspace"):
        assert read_destination() == (LINK, "mail@example.org")
        assert backup_probes.applied_mailbox() == "mail@example.org"
    with uploader_login():
        assert read_destination() == "42501"
    grant = (
        "GRANT EXECUTE ON FUNCTION public.stewardship_backup_destination_v1() TO {role}"
    )
    with uploader_login(grant):
        assert read_destination() == (LINK, "mail@example.org")


def test_a_login_that_only_takes_the_uploaders_role_is_refused(destination):
    """The caller check reads the session login, not a role it switched to.

    A stray login granted EXECUTE and membership in the uploader's role,
    with SET ROLE to it, is still refused: inside the definer only
    ``session_user`` names the caller.
    """
    stray = "test_destination_" + uuid4().hex
    grant = (
        "GRANT EXECUTE ON FUNCTION public.stewardship_backup_destination_v1() TO {role}"
    )
    with uploader_login(grant):
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f'CREATE ROLE "{stray}" LOGIN INHERIT')
            cursor.execute(f'GRANT "{UPLOADER}" TO "{stray}"')
            cursor.execute(f'SET SESSION AUTHORIZATION "{stray}"')
            cursor.execute(f'SET ROLE "{UPLOADER}"')
        try:
            assert read_destination() == "42501"
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
                cursor.execute("RESET SESSION AUTHORIZATION")
                cursor.execute(f'DROP OWNED BY "{stray}"')
                cursor.execute(f'DROP ROLE "{stray}"')
                cursor.execute(f'SET SESSION AUTHORIZATION "{UPLOADER}"')


def _statement(text, start, end):
    """The text from ``start`` to the end of the first ``end`` after it."""
    first = text.index(start)
    return text[first : text.index(end, first) + len(end)]


# 0176's destination definer, put back in place of 0193's: its body has no
# uploader, so it is what an install that stopped before 0193 would hold.
STALE_DESTINATION = (
    "CREATE OR REPLACE"
    + _statement(
        RECHECK_SQL, "CREATE FUNCTION public.stewardship_backup_destination_v1(", "$$;"
    )[len("CREATE") :]
    + " ALTER FUNCTION public.stewardship_backup_destination_v1() SECURITY DEFINER;"
)
# 0106's log writer, the body before 0193's, without the uploader.
WRITER = "CREATE OR REPLACE FUNCTION public.stewardship_operational_log_writer_v1("
STALE_WRITER = _statement(
    (MIGRATION_FILES / "0106_admin_input_refusal_log.sql").read_text(encoding="utf-8"),
    WRITER,
    "\nEND;\n$$;",
)
# 0193's writer with the uploader named a second time, outside the timeout
# clause (in web's arm).
WRITER_TWICE = _statement(PREPARATION_SQL, WRITER, "\nEND;\n$$;").replace(
    "OR (current_user='pk_stewardship_web' AND (",
    f"OR (current_user IN ('pk_stewardship_web','{UPLOADER}') AND (",
)


def test_the_stale_bodies_lack_the_uploader():
    """The bodies the check below must refuse really are the older ones."""
    assert UPLOADER not in STALE_DESTINATION
    assert UPLOADER not in STALE_WRITER
    assert "'pk_stewardship_backup_worker')" in STALE_WRITER
    assert WRITER_TWICE.count(UPLOADER) == 2


@pytest.mark.parametrize(
    "broken",
    [
        STALE_DESTINATION,
        STALE_WRITER,
        "GRANT EXECUTE ON FUNCTION public.stewardship_backup_destination_v1() "
        "TO PUBLIC",
        "ALTER FUNCTION public.stewardship_backup_destination_v1() SECURITY INVOKER",
        "ALTER FUNCTION public.stewardship_backup_destination_v1() VOLATILE",
        "ALTER FUNCTION public.stewardship_backup_destination_v1() "
        "SET search_path = public",
        "ALTER FUNCTION public.stewardship_operational_log_writer_v1() "
        "SECURITY DEFINER",
        "ALTER TABLE public.stewardship_operational_log "
        "DISABLE TRIGGER stewardship_operational_log_writer_v1",
        WRITER_TWICE,
        "DROP FUNCTION public.stewardship_backup_destination_v1()",
    ],
    ids=[
        "0176-destination",
        "0106-writer",
        "public-execute",
        "invoker",
        "volatile",
        "search-path",
        "writer-definer",
        "trigger-disabled",
        "uploader-twice",
        "dropped",
    ],
)
def test_the_preparation_migration_refuses_a_stale_or_partial_install(broken):
    """0193's closing DO block passes as installed and refuses anything else."""
    with connection.cursor() as cursor:
        cursor.execute(PREPARATION_CHECK)
        with pytest.raises(DatabaseError, match="0193"), transaction.atomic():
            cursor.execute(broken)
            cursor.execute(PREPARATION_CHECK)


def test_the_preparation_file_runs_again_harmlessly():
    """The whole file runs again (as the users swap test does) and checks itself.

    Rolled back, so the installed bodies stay for the tests that follow.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(PREPARATION_SQL)
        cursor.execute(
            "SELECT has_function_privilege('public', "
            "'public.stewardship_backup_destination_v1()', 'EXECUTE')"
        )
        assert cursor.fetchone() == (False,)
        transaction.set_rollback(True)


def test_smoke_send_reads_the_deployment_tag(workspace, monkeypatch):
    """``smoke --send`` tags its set folder as a real copy would (#305 L3).

    Only the uploader's profile sends since the contract release (#235): it
    admits the uploader's login first (which the real login's column grant
    on the runtime row's id then lets read the tag), then binds the newest
    set to its run row.
    """
    from parishkit.stewardship import (
        operator_commands,
        runtime_database,
        smoke,
        uploader_boundaries,
    )
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.backup_drive import deployment_tag

    admitted = []
    monkeypatch.setattr(
        operator_commands, "configure_operator_database", admitted.append
    )
    monkeypatch.setattr(
        uploader_boundaries,
        "admit_uploader_identity",
        lambda: admitted.append("login"),
    )
    monkeypatch.setattr(runtime_database, "require_current_schema", lambda **_: None)
    monkeypatch.setattr(smoke, "_bound_newest", lambda backups: ("set", backups))
    expected = deployment_tag(SystemConfiguration.objects.get().pk)
    configuration = SimpleNamespace(service_role=ServiceRole.BACKUP_UPLOADER)
    assert smoke._deployment_tag(configuration, "backups") == (
        expected,
        ("set", "backups"),
    )
    assert admitted == [configuration, "login"]


def page_post(browser, values):
    """Submit the Backups page as a browser navigation, to see the error page."""
    return browser.post(
        URL,
        values | {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value},
        HTTP_ACCEPT="text/html,*/*;q=0.8",
        HTTP_SEC_FETCH_MODE="navigate",
    )


def test_test_access_answers_in_place(workspace):
    """Test access posts in place (#519): the page's form names the region
    at the top, for a refused one's errors (#4219), Save opens the review
    dialog (#750) while Test access is no Review, and Test access's redirect
    is this page, whose status line runs the check. Once it settles, the
    passive status read's follow-up re-reads that line in place rather than
    reloading."""
    browser, _ = signed_in()
    page = browser.get(URL).content.decode()
    form = re.search(r'<form [^>]*data-in-place="backup-test"[^>]*>', page).group(0)
    assert f'action="{URL}#integration-offsite"' in form
    assert 'data-review-open="integration-review"' in form
    test = re.search(r'<button [^>]*value="test"[^>]*>', page).group(0)
    assert "data-review-skip" in test
    response = post(browser, URL, {"action": "test", "target": LINK})
    assert (response.status_code, response["Location"]) == (302, URL)
    probe = BackupDriveProbe.objects.get()
    assert b"data-live-pending" in browser.get(URL).content
    BackupDriveProbe.objects.filter(pk=probe.pk).update(
        state="failed", failure_kind="permission", completed_at=database_now_sql()
    )
    status = browser.get(URL + "status/").content.decode()
    follow = re.search(r"<a hidden data-live-follow[^>]*>", status).group(0)
    assert "data-in-place data-in-place-quiet" in follow
    assert f'href="{URL}#integration-status"' in follow


def test_test_access_refusals_say_what_to_fix(workspace):
    """A missing or wrong folder link names the problem, not "Check your entries".

    A wrong link is refused at the field, with the page drawn again around
    what was entered, as Save does (#1330); a missing one, with no folder
    saved, says to enter it.
    """
    browser, _ = signed_in()
    empty = page_post(browser, {"action": "test", "target": ""})
    assert empty.status_code == 400
    assert b"Enter the Google Drive folder link first." in empty.content
    assert b"then choose Test access." in empty.content
    document = "https://docs.google.com/document/d/x"
    wrong = page_post(browser, {"action": "test", "target": document})
    assert wrong.status_code == 400
    html = wrong.content.decode()
    error = 'id="id_target_error"'
    assert error in html and "Enter a link to a folder on drive.google.com." in html
    (field,) = re.findall(r'<input[^>]*name="target"[^>]*>', html)
    assert 'aria-invalid="true"' in field and "id_target_error" in field
    assert f'value="{document}"' in field
    assert not BackupDriveProbe.objects.exists()


def test_test_access_without_workspace_links_to_its_setup(auth_service, google):
    """Test access before Workspace mail says why and links to that page.

    The page shows it unavailable, named by that reason (#563); a request
    sent anyway is refused with the same reason.
    """
    browser, _ = signed_in()
    page = browser.get(URL).content.decode()
    (button,) = re.findall(r"<button[^>]*>(?=Test access)", page)
    assert " disabled" in button and 'aria-describedby="backup-test-reason"' in button
    assert "Google Workspace mail to be set up first" in page
    response = page_post(browser, {"action": "test", "target": LINK})
    assert response.status_code == 400
    assert (
        b"Test access needs Google Workspace mail to be set up first."
        in response.content
    )
    assert b'href="/admin/system/integrations/google_workspace/"' in (response.content)
    assert not BackupDriveProbe.objects.exists()


def test_a_check_needs_an_applied_workspace_integration():
    """With no Workspace mail applied there is no user a check may name."""
    assert insert_probe("mail@example.org") == "23514"


def test_the_probe_guard_is_a_non_callable_definer():
    """The guard reads applied settings as its owner and cannot be called."""
    for login in (
        lambda: task_login(ServiceRole.WEB, exact=True),
        lambda: target_login("google_workspace"),
    ):
        with login(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT prosecdef, proconfig, "
                "has_function_privilege(current_user, oid, 'EXECUTE') "
                "FROM pg_proc WHERE "
                "oid='public.stewardship_backup_probe_guard_v1()'::regprocedure"
            )
            definer, configuration, executable = cursor.fetchone()
            assert definer and not executable
            assert configuration == ["search_path=pg_catalog, public, pg_temp"]


def finished_probe(actor, state, failure=None, folder=FOLDER):
    """One access check the installer completed with ``state``."""
    probe = request_probe(actor, folder, "mail@example.org")
    BackupDriveProbe.objects.filter(pk=probe.pk).update(
        state=state, failure_kind=failure, completed_at=database_now_sql()
    )
    probe.refresh_from_db()
    return probe


def test_access_check_results_show_only_briefly(workspace, monkeypatch):
    """Pending shows until it resolves; results go after ten minutes or Save."""
    shown = backup_destination.PROBE_SHOWN_FOR
    tick = timedelta(microseconds=1)
    saved = [(None, False)]
    monkeypatch.setattr(
        backup_destination, "saved_folder_since", lambda since: saved[0]
    )

    def kind(actor, now):
        """The shown result's kind at ``now``, or None when hidden."""
        status = latest_probe(actor, now)
        return status and status.kind

    actor = uuid4()
    probe = request_probe(actor, FOLDER, "mail@example.org")
    probe.refresh_from_db()
    created = probe.created_at
    # Pending: shown until PROBE_WAIT, then as unanswered for ten minutes.
    assert kind(actor, created + PROBE_WAIT / 2) == "pending"
    assert kind(actor, created + PROBE_WAIT + shown) == "unanswered"
    assert kind(actor, created + PROBE_WAIT + shown + tick) is None
    # A closed "unanswered" check also ended at PROBE_WAIT, not at its close.
    actor = uuid4()
    probe = finished_probe(actor, "failed", "unanswered")
    assert kind(actor, probe.created_at + PROBE_WAIT + shown) == "unanswered"
    assert kind(actor, probe.created_at + PROBE_WAIT + shown + tick) is None
    for state, failure in (("succeeded", None), ("failed", "permission")):
        # Checks are append-only, so each case uses its own Administrator.
        actor = uuid4()
        done = finished_probe(actor, state, failure).completed_at
        saved[0] = (None, False)
        assert kind(actor, done + shown) == state
        assert kind(actor, done + shown + tick) is None
        # An unrelated configuration change keeps it...
        saved[0] = (FOLDER, False)
        assert kind(actor, done + shown / 2) == state
        # ...and so does saving a different folder after the test...
        saved[0] = ("0OtherFolder12345", True)
        assert kind(actor, done + shown / 2) == state
        # ...but saving the tested folder after the test hides it at once.
        saved[0] = (FOLDER, True)
        assert kind(actor, done + shown / 2) is None
    # Only the newest check counts: a hidden newer one never lets an older,
    # otherwise visible, result show instead.
    actor = uuid4()
    finished_probe(actor, "failed", "permission", folder="0OtherFolder12345")
    done = finished_probe(actor, "succeeded").completed_at
    saved[0] = (FOLDER, True)
    assert kind(actor, done + shown / 2) is None


def test_saving_a_folder_counts_only_backup_folder_changes(workspace):
    """Real versions: a save after the test counts; later ones don't."""
    store = workspace.store
    browser, _ = signed_in()
    other = "0OtherFolder12345"
    before = database_now_sql()
    preview = hidden(
        post(
            browser,
            URL,
            {
                "action": "preview",
                "base_digest": store.active().digest,
                "target": f"https://drive.google.com/drive/folders/{other}",
            },
        ),
        "preview",
    )
    apply(store, post(browser, URL, {"action": "confirm", "preview": preview}))
    after = database_now_sql()
    assert backup_destination.saved_folder_since(before) == (other, True)
    assert backup_destination.saved_folder_since(after) == (other, False)


def test_drive_retention_keeps_only_recorded_copies(offsite, monkeypatch):
    """The copy's prune reads verified sets from the recorded uploads.

    A complete folder with no ``uploaded`` row (its copy failed verification,
    or a restored database lacks the row) is never chosen over a recorded
    copy and is never trashed; of two recorded copies from one past day,
    only the newer is kept (the older is never an anchor again).
    """
    from parishkit.stewardship import backup

    monkeypatch.setattr(backup, "MINIMUM_SETS", 1)
    drive = offsite.drive
    folders = {}
    for name in ("20260801T020000Z", "20260801T140000Z", "20260801T200000Z"):
        folders[name] = drive.create_folder(name, FOLDER)
        for file_name in SEALED_FILES:
            drive._new(
                name=file_name, mime="x", parent=folders[name], size="6", md5="0" * 32
            )
    # A recent neighbour, so the clock check sees no multi-day gap.
    drive.create_folder("20260926T140000Z", FOLDER)
    for name in ("20260801T020000Z", "20260801T140000Z"):
        BackupUpload.objects.create(
            state="uploaded", set_name=name, manifest_digest="a" * 64, folder_id=FOLDER
        )
    assert copy(offsite) == {"state": "uploaded", "sets": 1}
    assert drive.items[folders["20260801T020000Z"]]["trashed"]
    assert not drive.items[folders["20260801T140000Z"]]["trashed"]
    assert not drive.items[folders["20260801T200000Z"]]["trashed"]


def test_a_second_copy_waits_for_the_copy_lock(offsite):
    """While one run holds the host's copy lock, another copies nothing."""
    with backup_offsite._copy_lock(offsite.configuration.paths["backups"]) as held:
        assert held
        assert copy(offsite) == {"state": "busy"}
    assert not offsite.drive.sets()
    assert copy(offsite) == {"state": "uploaded", "sets": 1}


def test_the_lock_holder_copies_a_set_taken_while_it_uploaded(offsite, monkeypatch):
    """A set finished while the holder uploaded is copied by its re-scan."""
    upload = backup_offsite.upload_set
    later = offsite.directory.parent / "20260927T140000Z"

    def upload_then_back_up(client, folder_id, directory, names, **options):
        """Upload, and meanwhile let another backup finish its set."""
        result = upload(client, folder_id, directory, names, **options)
        if not later.exists():
            later.mkdir(mode=0o700)
            write_sealed_set(later, b"later")
        return result

    monkeypatch.setattr(backup_offsite, "upload_set", upload_then_back_up)
    assert copy(offsite) == {"state": "uploaded", "sets": 2}
    assert offsite.drive.sets() == [offsite.directory.name, later.name]
    assert set(BackupUpload.objects.values_list("set_name", flat=True)) == {
        offsite.directory.name,
        later.name,
    }
