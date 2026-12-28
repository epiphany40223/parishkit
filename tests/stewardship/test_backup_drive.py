"""Off-site backup copies to Google Drive, against an in-memory Drive."""

import hashlib
import json
import logging
import os
from datetime import UTC, datetime

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import backup, backup_drive, observability
from parishkit.stewardship.backup_drive import (
    DriveClient,
    DriveFailure,
    folder_id_from_url,
    probe,
    prune,
    upload_set,
    with_retries,
)
from parishkit.stewardship.backup_offsite import SEALED_FILES, destination_from
from parishkit.stewardship.deployment import DeploymentProfile

from .drive_fakes import FakeDrive, write_sealed_set
from .google_refusals import (
    CREDENTIAL_FAULTS,
    GOOD_TOKEN,
    ODD_ANSWERS,
    answer_tokens,
)

FOLDER = "1AbCdEfGhIjKlMnOpQrStUv"


def timeouts(caplog):
    """The formatted timeout lines logged so far: their fields and level."""
    lines = [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]
    return [
        {**line["extra"], "level": line["level"]}
        for line in lines
        if "timeout" in line.get("extra", {})
    ]


def make_set(root, name="20260927T020000Z", content=b"sealed"):
    """Write one complete local sealed set and return its directory."""
    directory = root / name
    directory.mkdir()
    return write_sealed_set(directory, content)


@pytest.mark.parametrize(
    "link",
    [
        FOLDER,
        f"https://drive.google.com/drive/folders/{FOLDER}",
        f"https://drive.google.com/drive/folders/{FOLDER}?usp=sharing",
        f"https://drive.google.com/drive/u/1/folders/{FOLDER}",
        f"https://drive.google.com/open?id={FOLDER}",
        f"  https://drive.google.com/drive/folders/{FOLDER}  ",
    ],
)
def test_folder_links_parse(link):
    assert folder_id_from_url(link) == FOLDER


@pytest.mark.parametrize(
    "link",
    [
        None,
        "",
        "short",
        f"http://drive.google.com/drive/folders/{FOLDER}",
        f"https://drive.evil.example/drive/folders/{FOLDER}",
        f"https://docs.google.com/document/d/{FOLDER}/edit",
        "https://drive.google.com/drive/folders/",
        "https://drive.google.com/drive/folders/bad'quote12345",
    ],
)
def test_other_links_are_refused(link):
    with pytest.raises(ValueError):
        folder_id_from_url(link)


def test_failure_text_is_only_the_category():
    failure = DriveFailure("permission")
    assert str(failure) == "permission"
    assert "Content manager" in failure.message
    assert DriveFailure("mystery").message == DriveFailure.MESSAGES["unexpected"]
    assert DriveFailure("unavailable").retryable
    assert not DriveFailure("authorization").retryable


def test_upload_set_copies_and_is_idempotent(tmp_path):
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    first = upload_set(drive, FOLDER, directory, SEALED_FILES)
    uploads = drive.calls.count("upload")
    assert upload_set(drive, FOLDER, directory, SEALED_FILES) == first
    assert drive.calls.count("upload") == uploads == len(SEALED_FILES)
    assert drive.sets() == [directory.name]
    stored = {item["name"]: item for item in drive.children(first)}
    expected = hashlib.md5(
        (directory / SEALED_FILES[0]).read_bytes(), usedforsecurity=False
    ).hexdigest()
    assert stored[SEALED_FILES[0]]["md5Checksum"] == expected


def test_partial_earlier_copy_is_replaced(tmp_path):
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    drive.fail["upload"] = ["unavailable"]
    # First attempt: the folder is created, then the first upload fails.
    with pytest.raises(DriveFailure):
        upload_set(drive, FOLDER, directory, SEALED_FILES)
    partial = drive.children(FOLDER, tagged=True, folders=True)[0]["id"]
    replacement = upload_set(drive, FOLDER, directory, SEALED_FILES)
    assert replacement != partial
    assert drive.items[partial]["trashed"]
    assert drive.sets() == [directory.name]


def test_mismatched_upload_fails_verification(tmp_path):
    drive = FakeDrive(FOLDER)
    drive.corrupt = True
    with pytest.raises(DriveFailure) as caught:
        upload_set(drive, FOLDER, make_set(tmp_path), SEALED_FILES)
    assert caught.value.kind == "verification"


def logged_kinds(caplog):
    """The failure_kind of each formatted process-log line so far, with its level."""
    lines = [
        json.loads(observability.SafeJsonFormatter().format(record))
        for record in caplog.records
    ]
    return [
        (line["level"], line["extra"]["failure_kind"])
        for line in lines
        if "failure_kind" in line.get("extra", {})
    ]


@pytest.mark.parametrize("damage", ["sealed_file", "manifest", "unreadable"])
def test_a_set_that_no_longer_matches_its_manifest_is_not_copied(
    tmp_path, caplog, monkeypatch, damage
):
    """A damaged local set is refused before any upload, and never retried.

    Uploading it would verify the damaged bytes against themselves and record
    a good copy (#305 L1).
    """
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    if damage == "sealed_file":
        (directory / backup.DUMP).write_bytes(b"flipped bits")
    elif damage == "manifest":
        (directory / backup.MANIFEST).write_text("not json", encoding="utf-8")
    else:
        # An I/O error on a failing disk is per-set damage too (#357 review
        # L2), not an unexpected failure that stops the whole copy.
        opened = os.open

        def failing_open(path, *args, **kwargs):
            if path == backup.FILES:
                raise OSError(5, "Input/output error")
            return opened(path, *args, **kwargs)

        monkeypatch.setattr(os, "open", failing_open)
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    with pytest.raises(DriveFailure) as caught:
        upload_set(drive, FOLDER, directory, SEALED_FILES)
    assert caught.value.kind == "verification"
    assert not caught.value.retryable
    assert drive.calls.count("upload") == 0 and not drive.sets()
    assert logged_kinds(caplog) == [("ERROR", "backup_set_mismatch")]
    attempts = []

    def attempt():
        attempts.append(1)
        return upload_set(drive, FOLDER, directory, SEALED_FILES)

    with pytest.raises(DriveFailure):
        with_retries(attempt, sleep=lambda seconds: None)
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "plant",
    [
        "symlink",
        "fifo",
        "directory",
        "manifest_link",
        "set_link",
        "huge",
        "hard_link",
        "manifest_hard_link",
    ],
)
def test_a_set_with_a_planted_file_is_refused_before_any_upload(
    tmp_path, caplog, plant
):
    """Only regular files, opened without following a link, are copied (#235).

    A symlink planted in a set (to the uploader's own key, say, with a
    matching checksum in the manifest) is never followed, a FIFO never
    stalls the open, a file with a second name (a hard link planted to a
    file the backup cannot read) is not opened as the set's, and a manifest
    past the cap is not parsed.
    """
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    secret = tmp_path / "key.json"
    secret.write_bytes(b"the uploader's key")
    if plant == "symlink":
        (directory / backup.DUMP).unlink()
        (directory / backup.DUMP).symlink_to(secret)
    elif plant == "fifo":
        (directory / backup.FILES).unlink()
        os.mkfifo(directory / backup.FILES)
    elif plant == "directory":
        (directory / backup.FILES).unlink()
        (directory / backup.FILES).mkdir()
    elif plant == "manifest_link":
        moved = tmp_path / "manifest.json"
        (directory / backup.MANIFEST).rename(moved)
        (directory / backup.MANIFEST).symlink_to(moved)
    elif plant == "set_link":
        real = tmp_path / "real-set"
        directory.rename(real)
        directory.symlink_to(real)
    elif plant == "hard_link":
        os.link(directory / backup.DUMP, tmp_path / "second-name")
    elif plant == "manifest_hard_link":
        os.link(directory / backup.MANIFEST, tmp_path / "second-name")
    else:
        manifest = json.loads((directory / backup.MANIFEST).read_bytes())
        manifest["padding"] = "x" * backup_drive.MANIFEST_CAP
        (directory / backup.MANIFEST).write_text(json.dumps(manifest))
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    with pytest.raises(DriveFailure) as caught:
        upload_set(drive, FOLDER, directory, SEALED_FILES)
    assert caught.value.kind == "verification"
    assert not caught.value.retryable
    assert drive.calls.count("upload") == 0 and not drive.sets()
    assert logged_kinds(caplog) == [("ERROR", "backup_set_mismatch")]


def test_a_hard_linked_manifest_has_no_digest(tmp_path):
    """The selection's digest reads the manifest as the copy opens it (#235)."""
    from parishkit.stewardship.backup_offsite import _digest

    directory = make_set(tmp_path)
    data = (directory / backup.MANIFEST).read_bytes()
    assert _digest(directory) == hashlib.sha256(data).hexdigest()
    os.link(directory / backup.MANIFEST, tmp_path / "second-name")
    assert _digest(directory) is None


def test_a_set_swapped_since_its_digest_was_chosen_is_not_copied(tmp_path, caplog):
    """The uploaded manifest must be the one the caller bound (#235).

    A set replaced on disk after its digest was chosen agrees with its own
    manifest, but not with that digest: refused before any upload.
    """
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    bound = hashlib.sha256((directory / backup.MANIFEST).read_bytes()).hexdigest()
    for name in SEALED_FILES:
        (directory / name).unlink()
    write_sealed_set(directory, b"an impostor that agrees with itself")
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    with pytest.raises(DriveFailure) as caught:
        upload_set(drive, FOLDER, directory, SEALED_FILES, expected_digest=bound)
    assert caught.value.kind == "verification"
    assert not caught.value.retryable
    assert drive.calls.count("upload") == 0 and not drive.sets()
    assert logged_kinds(caplog) == [("ERROR", "backup_set_mismatch")]
    swapped = hashlib.sha256((directory / backup.MANIFEST).read_bytes()).hexdigest()
    upload_set(drive, FOLDER, directory, SEALED_FILES, expected_digest=swapped)
    assert drive.sets() == [directory.name]


def test_a_manifest_rewritten_after_its_check_is_not_what_is_uploaded(
    tmp_path, monkeypatch
):
    """The manifest is read once; the bytes checked are the bytes uploaded (#2318).

    The backup worker owns the manifest and can rewrite it in place after
    the copy has read and checked it. Such a rewrite must not reach Drive:
    the uploaded manifest is the one the bound digest matched, by its MD5.
    """
    drive = FakeDrive(FOLDER)
    directory = make_set(tmp_path)
    manifest = directory / backup.MANIFEST
    verified = manifest.read_bytes()
    bound = hashlib.sha256(verified).hexdigest()
    read = backup_drive.read_manifest

    def read_then_rewrite(handle):
        """Read as the copy does, then rewrite the same file in place."""
        data = read(handle)
        with open(manifest, "r+b") as rewritten:
            rewritten.write(b"X" * len(data))
        return data

    monkeypatch.setattr(backup_drive, "read_manifest", read_then_rewrite)
    upload_set(drive, FOLDER, directory, SEALED_FILES, expected_digest=bound)
    assert manifest.read_bytes() != verified
    stored = [
        item
        for item in drive.items.values()
        if item.get("name") == backup.MANIFEST and not item["trashed"]
    ]
    assert [(item["size"], item["md5"]) for item in stored] == [
        (str(len(verified)), hashlib.md5(verified, usedforsecurity=False).hexdigest())
    ]


def test_client_upload_sends_verified_bytes_as_given():
    """Bytes (a checked manifest) are uploaded as they are, with their length."""
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    session = FakeSession(
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "f", "size": "8", "md5Checksum": "m"}),
    )
    DriveClient(session).upload(b"manifest", "manifest.json", FOLDER)
    put = session.requests[1][2]
    assert put["headers"]["Content-Length"] == "8"
    assert put["data"].read() == b"manifest"


def test_a_manifest_at_the_cap_is_still_read(tmp_path):
    """The cap refuses only what is past it; a real manifest is far below."""
    directory = make_set(tmp_path)
    data = (directory / backup.MANIFEST).read_bytes()
    padded = data.rstrip(b"\n") + b" " * (backup_drive.MANIFEST_CAP - len(data))
    assert len(padded) <= backup_drive.MANIFEST_CAP
    (directory / backup.MANIFEST).write_bytes(padded)
    drive = FakeDrive(FOLDER)
    upload_set(drive, FOLDER, directory, SEALED_FILES)
    assert drive.sets() == [directory.name]


NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)


@pytest.fixture
def no_floor(monkeypatch):
    """Drop the newest-sets floor to one, so the date tiers alone decide."""
    monkeypatch.setattr(backup, "MINIMUM_SETS", 1)


def verified(drive, tag=None):
    """Every live set folder's name, as if each had a recorded copy."""
    return set(drive.sets(tag))


def drive_set(drive, name, *, files=SEALED_FILES):
    """Create one tagged set folder holding ``files``; return its ID."""
    folder = drive.create_folder(name, FOLDER)
    for file_name in files:
        drive._new(name=file_name, mime="x", parent=folder, size="6", md5="0" * 32)
    return folder


def test_prune_keeps_the_tiers_among_tagged_sets_only(no_floor):
    """Older sets beyond the anchors go; untagged and other names stay."""
    drive = FakeDrive(FOLDER)
    for day in range(1, 6):
        drive_set(drive, f"202608{day:02d}T020000Z")
        drive_set(drive, f"202608{day:02d}T140000Z")
    drive._new(name="20260101T020000Z", mime=backup_drive.FOLDER_MIME, parent=FOLDER)
    drive.create_folder("notes", FOLDER)
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    # August 1-5 are older than the 30 daily anchors: only August's newest.
    assert drive.sets() == ["20260805T140000Z", "notes"]
    untagged = [
        item for item in drive.items.values() if item.get("name") == "20260101T020000Z"
    ]
    assert not untagged[0]["trashed"]


def test_prune_keeps_every_recent_set_and_each_days_newest(no_floor):
    """A day of deploy backups stays a week; then only the day's newest."""
    drive = FakeDrive(FOLDER)
    deploys = [f"20260925T{hour:02d}0000Z" for hour in range(24)]
    older = [f"20260920T{hour:02d}0000Z" for hour in range(24)]
    for name in deploys + older:
        drive_set(drive, name)
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    assert drive.sets() == ["20260920T230000Z", *deploys]


def test_prune_counts_only_complete_folders(no_floor):
    """Partial folders never displace a verified set, and old ones go."""
    drive = FakeDrive(FOLDER)
    good = drive_set(drive, "20260910T020000Z")
    # Newer the same day, but each missing a file or a checksum: not copies.
    drive_set(drive, "20260910T140000Z", files=SEALED_FILES[:2])
    partial = drive_set(drive, "20260910T200000Z")
    drive._new(name="extra", mime="x", parent=partial)
    drive.items[
        next(
            key
            for key, item in drive.items.items()
            if item.get("parent") == partial and item["name"] == SEALED_FILES[0]
        )
    ]["md5"] = None
    # A partial folder inside the recent window may be a copy in progress.
    in_progress = drive_set(drive, "20260928T020000Z", files=())
    drive_set(drive, "20260927T140000Z")
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    assert drive.sets() == [
        "20260910T020000Z",
        "20260927T140000Z",
        "20260928T020000Z",
    ]
    assert not drive.items[good]["trashed"] and not drive.items[in_progress]["trashed"]


def test_prune_always_keeps_the_newest_complete_set(no_floor):
    """Even when every recent copy is partial and the newest good one is old."""
    drive = FakeDrive(FOLDER)
    drive_set(drive, "20240101T020000Z")
    drive_set(drive, "20240102T020000Z")
    drive_set(drive, "20240103T020000Z", files=SEALED_FILES[:1])
    drive_set(drive, "20260927T140000Z", files=SEALED_FILES[:1])
    drive_set(drive, "20260928T020000Z", files=SEALED_FILES[:1])
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    assert drive.sets() == [
        "20240102T020000Z",
        "20260927T140000Z",
        "20260928T020000Z",
    ]


def test_prune_spares_another_deployments_sets(no_floor):
    """Two deployments sharing one folder each prune only their own sets."""
    drive = FakeDrive(FOLDER, tag="deployment-a")
    for day in range(1, 4):
        drive_set(drive, f"202608{day:02d}T020000Z")
    drive.tag = "deployment-b"
    for day in range(1, 4):
        drive_set(drive, f"202608{day:02d}T120000Z")
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    assert drive.sets("deployment-b") == ["20260803T120000Z"]
    assert drive.sets("deployment-a") == [
        "20260801T020000Z",
        "20260802T020000Z",
        "20260803T020000Z",
    ]


def test_prune_keeps_only_recorded_copies_as_anchors(no_floor):
    """A complete folder whose copy failed verification never replaces a good one."""
    drive = FakeDrive(FOLDER)
    good = drive_set(drive, "20260910T020000Z")
    # Newer the same day and holding all three files, but no uploaded row:
    # its copy failed verification (or its row is missing). Left alone.
    unverified = drive_set(drive, "20260910T140000Z")
    older = drive_set(drive, "20260909T020000Z")
    drive_set(drive, "20260909T140000Z")
    prune(
        drive,
        FOLDER,
        verified={"20260910T020000Z", "20260909T020000Z", "20260909T140000Z"},
        now=NOW,
    )
    assert not drive.items[good]["trashed"]
    assert not drive.items[unverified]["trashed"]
    assert drive.items[older]["trashed"]


def test_a_failed_folder_listing_trashes_nothing(no_floor):
    """A children() error while checking completeness stops the prune."""
    drive = FakeDrive(FOLDER)
    for day in range(1, 6):
        drive_set(drive, f"202608{day:02d}T020000Z")
    names = verified(drive)
    listing = drive.children

    def failing(parent, **kwargs):
        if parent != FOLDER and parent == drive.children(FOLDER)[-1]["id"]:
            raise DriveFailure("unavailable")
        return listing(parent, **kwargs)

    drive.children = failing
    with pytest.raises(DriveFailure):
        prune(drive, FOLDER, verified=names, now=NOW)
    assert "trash" not in drive.calls
    assert drive.sets() == sorted(names)


def test_prune_keeps_a_floor_of_newest_sets():
    """A forward clock jump still leaves the newest verified sets."""
    drive = FakeDrive(FOLDER)
    names = [f"202608{day:02d}T020000Z" for day in range(1, 21)]
    for name in names:
        drive_set(drive, name)
    # Twelve hours after the newest set, a year on: the tiers keep one set.
    drive_set(drive, "20260820T140000Z")
    prune(drive, FOLDER, verified=verified(drive), now=datetime(2027, 9, 1, tzinfo=UTC))
    assert len(drive.sets()) == backup.MINIMUM_SETS


def test_a_suspect_clock_pauses_drive_retention(caplog, no_floor):
    """Days between the newest two sets: nothing is trashed, with a WARNING."""
    drive = FakeDrive(FOLDER)
    for day in range(1, 6):
        drive_set(drive, f"202608{day:02d}T020000Z")
    drive_set(drive, "20260929T020000Z")
    before = drive.sets()
    prune(drive, FOLDER, verified=verified(drive), now=NOW)
    assert drive.sets() == before
    assert any(
        getattr(record, "extra", {}).get("failure_kind")
        == "backup_retention_paused_gap"
        for record in caplog.records
    )


def test_client_queries_and_writes_the_deployment_tag():
    """The tag value in list queries and new folders is the deployment's."""
    tag = backup_drive.deployment_tag("0f6d1c2e-1111-4222-8333-444455556666")
    session = FakeSession(
        FakeResponse(200, {"files": []}), FakeResponse(200, {"id": "n"})
    )
    client = DriveClient(session, tag=tag)
    client.children(FOLDER, tagged=True)
    client.create_folder("20260901T020000Z", FOLDER)
    query = session.requests[0][2]["params"]["q"]
    assert f"value='{tag}'" in query
    assert session.requests[1][2]["json"]["appProperties"] == {
        backup_drive.TAG_KEY: tag
    }
    for bad in ("", "v1' or 1=1", "x" * 101, None):
        with pytest.raises(ValueError):
            DriveClient(session, tag=bad)


def test_probe_writes_and_trashes(tmp_path):
    drive = FakeDrive(FOLDER)
    probe(drive, FOLDER)
    files = [item for item in drive.items.values() if item.get("parent") == FOLDER]
    assert len(files) == 1 and files[0]["trashed"]


@pytest.mark.parametrize(
    ("drive", "kind"),
    [
        (FakeDrive("elsewhere00000"), "not_found"),
        (FakeDrive(FOLDER, can_add=False), "permission"),
    ],
)
def test_probe_reports_categories(drive, kind):
    with pytest.raises(DriveFailure) as caught:
        probe(drive, FOLDER)
    assert caught.value.kind == kind


def test_retries_transient_failures_only():
    pauses = []
    outcomes = [DriveFailure("unavailable"), DriveFailure("unavailable"), "done"]

    def action():
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert with_retries(action, sleep=pauses.append) == "done"
    assert pauses == [10, 60]

    def refused():
        raise DriveFailure("permission")

    with pytest.raises(DriveFailure):
        with_retries(refused, sleep=pauses.append)
    assert pauses == [10, 60]


def test_no_retry_starts_past_the_deadline():
    """A copy that has run out of time fails now instead of retrying later."""
    pauses = []

    def unavailable():
        raise DriveFailure("unavailable")

    with pytest.raises(DriveFailure):
        with_retries(unavailable, sleep=pauses.append, deadline=5, clock=lambda: 0)
    assert pauses == []


def test_a_retry_refused_by_the_budget_is_logged(caplog):
    """The refused retry names the budget and how much of it had passed."""
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")

    def unavailable():
        raise DriveFailure("unavailable")

    with pytest.raises(DriveFailure):
        with_retries(
            unavailable,
            sleep=lambda seconds: None,
            deadline=100,
            clock=lambda: 95,
            budget_seconds=100,
        )
    [line] = timeouts(caplog)
    assert line["timeout"] == "drive_retry_budget"
    assert (line["limit_seconds"], line["elapsed_seconds"]) == (100, 95)
    assert line["level"] == "WARNING"


class FakeResponse:
    """A minimal ``requests`` response."""

    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self.body = body or {}
        self.headers = headers or {}

    def json(self):
        return self.body


class FakeSession:
    """Replays scripted responses and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def error(status, reason):
    """A Drive JSON error body with one reason."""
    return FakeResponse(status, {"error": {"errors": [{"reason": reason}]}})


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (error(401, "authError"), "authorization"),
        (error(403, "accessNotConfigured"), "api_disabled"),
        (error(403, "userRateLimitExceeded"), "unavailable"),
        (error(403, "insufficientFilePermissions"), "permission"),
        (error(404, "notFound"), "not_found"),
        (FakeResponse(500), "unavailable"),
    ],
)
def test_client_classifies_errors(response, kind):
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(response)).folder(FOLDER)
    assert caught.value.kind == kind


def test_a_request_timeout_is_logged_and_counts_as_unavailable(caplog):
    """A request stopped by its own timeout says so in the process log."""
    from requests import ReadTimeout

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(ReadTimeout("slow"))).folder(FOLDER)
    assert caught.value.kind == "unavailable"
    [line] = timeouts(caplog)
    assert line["timeout"] == "drive_request"
    assert line["limit_seconds"] == backup_drive.REQUEST_SECONDS
    assert line["elapsed_seconds"] >= 0
    assert "slow" not in json.dumps(line)


class Clock:
    """A settable monotonic clock for budget tests."""

    def __init__(self, now=0):
        self.now = now

    def __call__(self):
        return self.now


def budgeted(session, clock, budget=100):
    """A client whose copy budget started at time 0 and lasts ``budget``."""
    return DriveClient(session, deadline=budget, budget_seconds=budget, clock=clock)


def test_a_request_timeout_is_cut_to_the_time_left_in_the_budget(caplog):
    """Near the deadline a request may not wait its full timeout (#305 L5).

    When the shortened timeout fires, the budget is what stopped the copy:
    it is logged as the copy budget and no retry follows.
    """
    from requests import ReadTimeout

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    session = FakeSession(ReadTimeout("slow"))
    with pytest.raises(DriveFailure) as caught:
        budgeted(session, Clock(70)).folder(FOLDER)
    assert session.requests[0][2]["timeout"] == 30
    assert caught.value.kind == "unavailable" and not caught.value.retryable
    [line] = timeouts(caplog)
    assert (line["timeout"], line["limit_seconds"]) == ("drive_copy_budget", 100)
    assert line["elapsed_seconds"] == 70


def test_a_request_far_from_the_deadline_keeps_its_own_timeout(caplog):
    """Its own timeout firing is still a retryable Drive request timeout."""
    from requests import ReadTimeout

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    session = FakeSession(ReadTimeout("slow"))
    with pytest.raises(DriveFailure) as caught:
        budgeted(session, Clock(0), budget=1000).folder(FOLDER)
    assert session.requests[0][2]["timeout"] == backup_drive.REQUEST_SECONDS
    assert caught.value.retryable
    assert [line["timeout"] for line in timeouts(caplog)] == ["drive_request"]


def test_an_upload_that_stalls_past_the_deadline_is_a_budget_stop(tmp_path, caplog):
    """A stall that outlasts the budget is the budget's stop (#357 review M2).

    The upload started with most of the budget left, so its own per-socket
    timeout (``UPLOAD_SECONDS``) applied; it sent for a long time and then
    stalled past the deadline. It is logged as the budget and not retried,
    and the overrun is at most that short timeout.
    """
    from requests import ReadTimeout

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    path = tmp_path / "file"
    path.write_bytes(b"x" * 8)
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    clock = Clock(0)

    class Stalling(FakeSession):
        """Sends for most of the budget, then stalls until the timeout fires."""

        def request(self, method, url, **kwargs):
            if method == "PUT":
                clock.now += 950 + kwargs["timeout"]
            return super().request(method, url, **kwargs)

    session = Stalling(
        FakeResponse(200, headers={"Location": location}), ReadTimeout("stalled")
    )
    with pytest.raises(DriveFailure) as caught:
        budgeted(session, clock, budget=1000).upload(path, "file", FOLDER)
    assert session.requests[1][2]["timeout"] == backup_drive.UPLOAD_SECONDS
    assert not caught.value.retryable
    assert [line["timeout"] for line in timeouts(caplog)] == ["drive_copy_budget"]
    assert backup_drive.UPLOAD_SECONDS <= 300


def test_no_request_starts_once_the_budget_is_spent(caplog):
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    session = FakeSession()
    with pytest.raises(DriveFailure) as caught:
        budgeted(session, Clock(101)).folder(FOLDER)
    assert session.requests == [] and not caught.value.retryable
    [line] = timeouts(caplog)
    assert (line["timeout"], line["elapsed_seconds"]) == ("drive_copy_budget", 101)


class ReadingSession(FakeSession):
    """Reads the upload body in small blocks, as requests does while sending."""

    def __init__(self, clock, *responses):
        super().__init__(*responses)
        self.clock = clock
        self.sent = b""

    def request(self, method, url, **kwargs):
        body = kwargs.get("data")
        if hasattr(body, "read"):
            assert len(body) == int(kwargs["headers"]["Content-Length"])
            while block := body.read(4):
                self.sent += block
                self.clock.now += 10
        return super().request(method, url, **kwargs)


def test_an_upload_stops_sending_when_the_budget_runs_out(tmp_path, caplog):
    """A long upload started near the deadline does not run past it (#305 L5).

    A requests timeout bounds each socket operation, not the upload; the
    body itself checks the budget between blocks.
    """
    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    path = tmp_path / "file"
    path.write_bytes(b"x" * 40)
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    clock = Clock(60)
    session = ReadingSession(
        clock,
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "f", "size": "40", "md5Checksum": "m"}),
    )
    with pytest.raises(DriveFailure) as caught:
        budgeted(session, clock).upload(path, "file", FOLDER)
    assert not caught.value.retryable
    assert session.sent == b"x" * 16
    [line] = timeouts(caplog)
    assert (line["timeout"], line["limit_seconds"]) == ("drive_copy_budget", 100)
    assert line["elapsed_seconds"] == 100
    # With time to spare, the same upload sends every byte.
    clock.now = 0
    session.responses = [
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "f", "size": "40", "md5Checksum": "m"}),
    ]
    session.sent = b""
    budgeted(session, clock, budget=1000).upload(path, "file", FOLDER)
    assert session.sent == b"x" * 40


def test_an_access_check_waits_at_most_its_short_timeout_per_request():
    """Every request of a "Test access" check, the upload too, uses the
    client's short timeout, so a hung Drive cannot stall the installer."""
    from parishkit.stewardship.backup_probes import PROBE_REQUEST_SECONDS

    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    session = FakeSession(
        FakeResponse(
            200,
            {
                "id": FOLDER,
                "mimeType": backup_drive.FOLDER_MIME,
                "capabilities": {"canAddChildren": True},
            },
        ),
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "marker0123456", "size": "1", "md5Checksum": "m"}),
        FakeResponse(200, {"id": "marker0123456"}),
    )
    probe(DriveClient(session, request_seconds=PROBE_REQUEST_SECONDS), FOLDER)
    assert [request[2]["timeout"] for request in session.requests] == [
        PROBE_REQUEST_SECONDS
    ] * 4


def test_a_token_fetch_timeout_is_logged_like_a_request_timeout(caplog):
    """The access token fetch reports its timeout wrapped as a TransportError.

    It is the same kind of stop as a Drive request's own timeout, so it is
    logged with its limit and may be retried (#357 review L3).
    """
    from google.auth.exceptions import TransportError
    from requests import ConnectTimeout

    caplog.set_level(logging.WARNING, logger="parishkit.stewardship")
    try:
        raise TransportError("token") from ConnectTimeout("slow")
    except TransportError as wrapped:
        failure = wrapped
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(failure), request_seconds=15).folder(FOLDER)
    assert caught.value.kind == "unavailable" and caught.value.retryable
    [line] = timeouts(caplog)
    assert (line["timeout"], line["limit_seconds"]) == ("drive_request", 15)
    # Any other transport failure is an outage, not a timeout.
    caplog.clear()
    with pytest.raises(DriveFailure):
        DriveClient(FakeSession(TransportError("refused"))).folder(FOLDER)
    assert timeouts(caplog) == []


def test_the_token_fetch_tries_its_connection_once(monkeypatch):
    """Google's default token session retries a connection three more times.

    A "Test access" check must fit the installer's heartbeat limit, so the
    token fetch gets a plain session: one attempt per request timeout.
    """
    from google.oauth2 import credentials as oauth_credentials

    from parishkit.google import auth
    from parishkit.stewardship.accounts import integration_candidates

    monkeypatch.setattr(integration_candidates, "workspace_info", lambda value: {})
    monkeypatch.setattr(
        auth,
        "load_service_account_info",
        lambda info, **kwargs: oauth_credentials.Credentials(token="t"),
    )
    session = backup_drive.workspace_session(
        b"key", subject="mail@example.org", profile=DeploymentProfile.PRODUCTION
    )
    adapter = session._auth_request.session.get_adapter("https://oauth2.example")
    assert adapter.max_retries.total == 0


def test_the_budget_stops_a_real_requests_upload_mid_body():
    """Pin the requests/urllib3 behavior the upload budget relies on.

    requests reads a file body in blocks while sending, and an exception
    raised by the body's read comes out of the request unchanged, not
    wrapped as a connection error (#357 review L5b). A local server stands
    in for Drive.
    """
    import io
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import requests

    received = []
    # Each handler releases once when it is done with its request. The
    # aborted upload's handler is still reading when requests raises and
    # only records its partial body once the closed socket wakes it, which
    # on a busy runner can be after the next upload (#2285), so the test
    # waits for each handler before it sends again or asserts.
    handled = threading.Semaphore(0)

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self):
            """Record the body length that arrived, then answer 200."""
            try:
                length = int(self.headers["Content-Length"])
                data = self.rfile.read(length)
                received.append(len(data))
                self.send_response(200)
                self.end_headers()
            finally:
                handled.release()

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            pass  # the aborted upload's half-read body

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    data = b"x" * (1024 * 1024)
    try:
        reads = []

        def remaining():
            reads.append(1)
            return 3 - len(reads)

        body = backup_drive._BoundedBody(io.BytesIO(data), len(data), remaining)
        with pytest.raises(backup_drive._BudgetSpent):
            requests.put(
                url, data=body, headers={"Content-Length": str(len(data))}, timeout=5
            )
        assert len(reads) == 3
        assert handled.acquire(timeout=5), "upload handler did not finish"
        assert all(length < len(data) for length in received)
        body = backup_drive._BoundedBody(io.BytesIO(data), len(data), lambda: 60)
        response = requests.put(
            url, data=body, headers={"Content-Length": str(len(data))}, timeout=5
        )
        assert handled.acquire(timeout=5), "upload handler did not finish"
        assert response.status_code == 200 and received[-1] == len(data)
    finally:
        server.shutdown()
        server.server_close()


def test_timeout_and_drive_fields_are_closed_values():
    """Only reviewed words and whole seconds reach the process log."""
    from parishkit.stewardship.jobs.backup_models import FAILURE_KINDS

    assert set(FAILURE_KINDS) == observability.DRIVE_FAILURES
    for bad in (
        {"timeout": "free text"},
        {"drive_failure": "Google said no"},
        {"limit_seconds": -1},
        {"elapsed_seconds": 1.5},
        {"elapsed_seconds": True},
    ):
        with pytest.raises(ValueError):
            observability.emit(observability.Event.TASK_FAILED, **bad)


@pytest.mark.parametrize(
    "reason", ["storageQuotaExceeded", "teamDriveFileLimitExceeded"]
)
def test_a_full_drive_is_told_to_make_room(reason):
    """#4105: the user's access may be right, so a full Drive is named first."""
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(error(403, reason))).folder(FOLDER)
    assert caught.value.kind == "permission" and not caught.value.retryable
    assert "If Google Drive is full, make room there." in caught.value.message


def token_client(monkeypatch):
    """The real session over a stand-in key; only HTTP itself is replaced."""
    from google.oauth2 import _client as google_client
    from google.oauth2 import credentials as oauth_credentials

    from parishkit.google import auth
    from parishkit.stewardship.accounts import integration_candidates

    class Key(oauth_credentials.Credentials):
        """A service account's exchange, without the signature."""

        def refresh(self, request):
            """Ask Google's token address as google-auth does."""
            self.token, self.expiry, _ = google_client.jwt_grant(
                request, "https://oauth2.googleapis.com/token", b"synthetic-jwt"
            )

    monkeypatch.setattr("google.auth._exponential_backoff.time.sleep", lambda s: None)
    monkeypatch.setattr(integration_candidates, "workspace_info", lambda value: {})
    monkeypatch.setattr(
        auth, "load_service_account_info", lambda info, **kwargs: Key(token=None)
    )
    return DriveClient(
        backup_drive.workspace_session(
            b"key", subject="mail@example.org", profile=DeploymentProfile.PRODUCTION
        )
    )


@pytest.mark.parametrize(
    "status,body", CREDENTIAL_FAULTS.values(), ids=CREDENTIAL_FAULTS
)
def test_a_named_fault_of_the_key_is_not_tried_again(monkeypatch, status, body):
    """#4105: the advice to look in Google's Admin console is for these only."""
    answer_tokens(monkeypatch, (status, body))
    with pytest.raises(DriveFailure) as caught:
        token_client(monkeypatch).folder(FOLDER)
    assert caught.value.kind == "authorization" and not caught.value.retryable


# The clock has its own test below, and this session has no size limit.
PASSING = {
    name: answer
    for name, answer in ODD_ANSWERS.items()
    if name not in {"a wrong clock", "a 200 past the size limit"}
}


@pytest.mark.parametrize("status,body", PASSING.values(), ids=PASSING)
def test_a_copy_goes_on_after_an_odd_token_answer(monkeypatch, status, body):
    """#4105: tried again as when Drive itself is away, with the same advice."""
    folder = {
        "mimeType": backup_drive.FOLDER_MIME,
        "capabilities": {"canAddChildren": True},
    }
    # google-auth itself asks up to three times for some of them.
    answer_tokens(monkeypatch, (status, body))
    client, pauses = token_client(monkeypatch), []
    with pytest.raises(DriveFailure) as caught:
        client.folder(FOLDER)
    assert caught.value.kind == "unavailable" and caught.value.retryable
    assert "Admin console" not in caught.value.message

    def back(seconds):
        """Google answers again during the pause."""
        pauses.append(seconds)
        answer_tokens(monkeypatch, (200, GOOD_TOKEN), (200, json.dumps(folder)))

    assert with_retries(lambda: client.folder(FOLDER), sleep=back) == folder
    assert pauses == [10]


def test_a_wrong_clock_is_not_a_refused_delegation(caplog):
    """#4066: the reason names the date and time, the log names the clock, and
    the copy isn't tried again within the minute."""
    from .google_refusals import CLOCK_REFUSED, KEY_REFUSED, refusal

    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(refusal(CLOCK_REFUSED))).folder(FOLDER)
    assert caught.value.kind == "unavailable" and not caught.value.retryable
    assert "this server's date and time" in caught.value.message
    formatter = observability.SafeJsonFormatter()
    lines = [json.loads(formatter.format(record)) for record in caplog.records]
    assert [(line["message"], line["extra"]) for line in lines] == [
        (
            "task_failed",
            {
                "failure_kind": "google_refused_for_clock",
                "drive_failure": "unavailable",
            },
        )
    ]
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(refusal(KEY_REFUSED))).folder(FOLDER)
    assert caught.value.kind == "authorization"


def test_client_checks_folder_shape():
    folder = {"mimeType": backup_drive.FOLDER_MIME, "capabilities": {}}
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(FakeResponse(200, folder))).folder(FOLDER)
    assert caught.value.kind == "permission"
    with pytest.raises(DriveFailure) as caught:
        DriveClient(FakeSession(FakeResponse(200, {"mimeType": "text/plain"}))).folder(
            FOLDER
        )
    assert caught.value.kind == "not_folder"


def test_client_lists_all_pages_on_shared_drives():
    session = FakeSession(
        FakeResponse(200, {"files": [{"id": "a"}], "nextPageToken": "next"}),
        FakeResponse(200, {"files": [{"id": "b"}]}),
    )
    assert [item["id"] for item in DriveClient(session).children(FOLDER)] == ["a", "b"]
    params = session.requests[1][2]["params"]
    assert params["supportsAllDrives"] == "true"
    assert params["pageToken"] == "next"


def test_client_upload_uses_a_resumable_session(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"ciphertext")
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    session = FakeSession(
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "f", "size": "10", "md5Checksum": "m"}),
    )
    assert DriveClient(session).upload(path, "file", FOLDER)["id"] == "f"
    assert session.requests[1][:2] == ("PUT", location)


def test_client_upload_verifies_against_a_shared_drive_reply(tmp_path):
    """Drive's real replies: fields go on the session start, then are read back.

    The final PUT of a resumable upload returns only the fields chosen when
    the session started; a shared drive with no ``fields`` there replies
    with just id, name and type. The client asks for size and MD5 up front,
    and reads them back if a reply still lacks them, so the copy verifies.
    """
    path = tmp_path / "database.pgdump.sealed"
    path.write_bytes(b"ciphertext")
    digest = hashlib.md5(b"ciphertext", usedforsecurity=False).hexdigest()
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    default_reply = {
        "kind": "drive#file",
        "id": "1FileIdOnSharedDrive0",
        "name": path.name,
        "mimeType": "application/octet-stream",
    }
    session = FakeSession(
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, default_reply),
        FakeResponse(
            200, {"id": "1FileIdOnSharedDrive0", "size": "10", "md5Checksum": digest}
        ),
    )
    result = DriveClient(session).upload(path, path.name, FOLDER)
    assert (result["size"], result["md5Checksum"]) == ("10", digest)
    start, put, read_back = session.requests
    assert start[2]["params"]["fields"] == "id,size,md5Checksum"
    assert start[2]["params"]["supportsAllDrives"] == "true"
    assert put[:2] == ("PUT", location)
    assert read_back[:2] == ("GET", f"{backup_drive.API}/1FileIdOnSharedDrive0")
    assert read_back[2]["params"]["supportsAllDrives"] == "true"


def test_client_upload_reads_nothing_back_when_the_reply_is_complete(tmp_path):
    """A reply that already has size and MD5 needs no extra request."""
    path = tmp_path / "file"
    path.write_bytes(b"ciphertext")
    location = f"{backup_drive.UPLOAD}?uploadType=resumable&upload_id=x"
    session = FakeSession(
        FakeResponse(200, headers={"Location": location}),
        FakeResponse(200, {"id": "f", "size": "10", "md5Checksum": "m"}),
    )
    DriveClient(session).upload(path, "file", FOLDER)
    assert [request[0] for request in session.requests] == ["POST", "PUT"]


def test_client_refuses_an_unexpected_upload_location(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"ciphertext")
    session = FakeSession(
        FakeResponse(200, headers={"Location": "https://attacker.example/upload"})
    )
    with pytest.raises(DriveFailure):
        DriveClient(session).upload(path, "file", FOLDER)


def integration(kind, settings):
    """One canonical integration record."""
    return {"values": {"kind": kind, "settings": settings}}


def test_destination_needs_backup_and_workspace():
    workspace = integration("google_workspace", {"delegated_email": "mail@example.org"})
    backup = integration(
        "backup", {"target": f"https://drive.google.com/drive/folders/{FOLDER}"}
    )
    assert destination_from({"sections": {"integrations": [workspace]}}) is None
    assert destination_from({"sections": {"integrations": [backup]}}) is None
    assert destination_from({"sections": {"integrations": [workspace, backup]}}) == (
        FOLDER,
        "mail@example.org",
    )
    broken = integration("backup", {"target": "https://example.org/x"})
    with pytest.raises(ConfigError):
        destination_from({"sections": {"integrations": [workspace, broken]}})
