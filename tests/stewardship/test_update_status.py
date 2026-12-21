"""The portal's reader of the updater's status file (#3553; HT-R-031).

It trusts nothing about the file: each thing that can be wrong with it is an
answer, never an exception, and no text of the file's own gets out.
"""

import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_status
from parishkit.stewardship.update_status import Trouble, Updates

NOW = datetime(2054, 10, 2, 12, tzinfo=UTC)
CHECKED = datetime(2054, 10, 2, 3, tzinfo=UTC)
UPDATED = datetime(2054, 9, 20, 3, 4, 5, tzinfo=UTC)
BROKE = datetime(2054, 10, 1, 3, 5, 6, tzinfo=UTC)
LAST = {
    "time": "2054-09-20T03:04:05Z",
    "from": "stewardship-v1.60.0",
    "to": "stewardship-v1.61.0",
    "step": "cleanup",
    "outcome": "done",
    "message": "Updated.",
}
REPORT = {
    "format": 1,
    "product": "stewardship",
    "updater": {"release": "stewardship-v1.61.0", "sha256": "a" * 64},
    "running": "stewardship-v1.61.0",
    "held_for_person": False,
    "failed": None,
    "waiting": None,
    "last_check": {"time": "2054-10-02T03:00:00Z", "result": "none"},
    "last_update": LAST,
}
FAILED = {
    "release": "stewardship-v1.62.0",
    "time": "2054-10-01T03:05:06Z",
    "step": "start_background",
    "outcome": "rolled back",
}
FAILURE = Trouble("failed", BROKE, "1.62.0", "start background")
UNREADABLE = Updates("unreadable", trouble=Trouble("unreadable"))
MARKUP = "<script>alert(1)</script>"


@pytest.fixture
def answer(tmp_path, monkeypatch):
    """Write a report (bytes as they are, anything else as JSON) and read it,
    as a site that runs 1.61.0."""
    monkeypatch.setattr(update_status, "VERSION", "1.61.0")

    def read(content, now=NOW):
        path = tmp_path / "update-status.json"
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        path.write_bytes(content)
        return update_status.read(now, path)

    return read


def test_an_ordinary_report(answer):
    """The last check and the last update, in UTC, and nothing to do."""
    found = answer(REPORT)
    assert found == Updates("known", None, CHECKED, UPDATED, True, since=CHECKED)


def test_a_server_that_has_never_updated(answer):
    """The updater's first checks report no update at all."""
    first = {key: value for key, value in REPORT.items() if key != "last_update"}
    assert answer(first) == Updates("known", None, CHECKED, since=CHECKED)


STOPPED = Trouble("stopped", CHECKED)


@pytest.mark.parametrize(
    ("result", "alone", "marked"),
    [
        # Nothing to install, a busy site (tried again), an unknown word.
        *((word, None, FAILURE) for word in ("none", "done", "deferred", "new word")),
        # The mark stays for weeks, and must not hide that nothing installs.
        *((word, STOPPED, STOPPED) for word in ("refused", "abandoned", "interrupted")),
        ("failed", STOPPED, FAILURE),
    ],
)
def test_each_result_of_a_check(answer, result, alone, marked):
    """Its trouble, without and with a failed release's mark (HT-R-032)."""
    report = {**REPORT, "last_check": {**REPORT["last_check"], "result": result}}
    assert answer(report).trouble == alone
    assert answer({**report, "failed": FAILED}).trouble == marked


@pytest.mark.parametrize(
    ("release", "said"),
    [("1.60.0", False), ("1.61.0", False), ("1.61.1", True), ("1.100.0", True)],
)
def test_a_failure_is_settled_once_that_release_or_a_newer_one_runs(
    answer, release, said
):
    """The updater keeps its mark until that release itself runs (HT-R-032)."""
    failed = {**FAILED, "release": f"stewardship-v{release}"}
    found = answer({**REPORT, "failed": failed}).trouble
    assert found == (FAILURE._replace(version=release) if said else None)


@pytest.mark.parametrize("outcome", ["failed", "interrupted", "abandoned", None])
def test_an_update_held_for_a_person(answer, outcome):
    """It comes first, and names no release: the last update may be an earlier
    one, as after a run killed outright. Only a "done" update was installed."""
    last = {**LAST, "outcome": outcome}
    held = {**REPORT, "held_for_person": True, "failed": FAILED, "last_update": last}
    for now in (NOW, NOW + timedelta(days=30)):
        found = answer(held, now)
        assert (found.trouble, found.done) == (Trouble("held"), False)


def test_an_old_report(answer):
    """No check for more than three days: nothing is installed, whatever the
    last one said."""
    later = CHECKED + timedelta(days=3)
    assert answer(REPORT, later).trouble is None
    later += timedelta(seconds=1)
    refused = {**REPORT, "last_check": {**REPORT["last_check"], "result": "refused"}}
    for report in (REPORT, refused, {**REPORT, "failed": FAILED}):
        assert answer(report, later).trouble == Trouble("stale", CHECKED)


def test_every_trouble_that_holds(answer):
    """Home says the first; the alerts must see the failure behind it."""
    refused = {**REPORT["last_check"], "result": "refused"}
    report = {**REPORT, "failed": FAILED, "last_check": refused}
    stale = Trouble("stale", CHECKED)
    later = CHECKED + timedelta(days=4)
    assert answer(REPORT).troubles == ()
    assert answer(report).troubles == (STOPPED, FAILURE)
    found = answer({**report, "held_for_person": True}, later)
    assert found.troubles == (Trouble("held"), stale, STOPPED, FAILURE)
    assert found.trouble == found.troubles[0]


def test_a_check_in_the_future(answer):
    """A few minutes are a clock set right. More is no time of a check, which
    would otherwise hide for years that the checks have stopped."""
    ahead = CHECKED - update_status.AHEAD
    assert answer(REPORT, ahead).trouble is None
    assert answer(REPORT, ahead - timedelta(seconds=1)) == UNREADABLE


def stamp(moment):
    """A time as the updater writes it."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


SUCCEEDED = datetime(2054, 9, 28, 3, tzinfo=UTC)
WORKED = stamp(SUCCEEDED)
FIRST = datetime(2054, 9, 25, 3, 1, 2, tzinfo=UTC)
# Far beyond any time these tests read the file at.
LATER = "2055-01-01T00:00:00Z"


@pytest.mark.parametrize(
    ("fields", "since"),
    [
        # An updater from before #3574 writes neither field.
        ({}, None),
        (
            {
                "last_successful_check": {"time": WORKED, "turn": "2054-09-28"},
                "first_written": stamp(FIRST),
            },
            SUCCEEDED,
        ),
        # The turn means nothing here, whatever it holds (null for --now).
        ({"last_successful_check": {"time": WORKED, "turn": None}}, SUCCEEDED),
        ({"last_successful_check": {"time": WORKED, "turn": [1]}}, SUCCEEDED),
        ({"last_successful_check": {"time": WORKED}}, SUCCEEDED),
        # No check has succeeded: from when the file was first written ...
        ({"last_successful_check": None, "first_written": stamp(FIRST)}, FIRST),
        # ... or, when that cannot be used, from the last check.
        ({"last_successful_check": None}, None),
        ({"last_successful_check": None, "first_written": None}, None),
        ({"last_successful_check": None, "first_written": "2054-09-25"}, None),
        ({"last_successful_check": None, "first_written": FIRST.timestamp()}, None),
        ({"last_successful_check": None, "first_written": LATER}, None),
    ],
    ids=str,
)
def test_stale_counts_from_the_last_successful_check(answer, fields, since):
    """A timer's updater writes the last check every run, so that alone would
    never grow old: three days are counted from the last check that worked
    (``since``; None here means the last check's own time). Only that time is
    one Home may call a check that worked."""
    report = {**REPORT, **fields}
    if since is None:
        since = CHECKED
    else:
        # The last check is a quarter of an hour old, whatever happens.
        late = since + update_status.STALE - timedelta(minutes=15)
        report["last_check"] = {"time": stamp(late), "result": "none"}
    edge = since + update_status.STALE
    found = answer(report, edge)
    assert (found.since, found.trouble) == (since, None)
    found = answer(report, edge + timedelta(seconds=1))
    stale = Trouble("stale", since, worked=since == SUCCEEDED)
    assert (found.since, found.trouble) == (since, stale)


def test_a_successful_check_in_the_future(answer):
    """Refused as the last check is: it would hide that checks stopped."""

    def report(moment):
        succeeded = {"time": stamp(moment), "turn": None}
        return {**REPORT, "last_successful_check": succeeded}

    ahead = CHECKED + update_status.AHEAD
    assert answer(report(ahead), CHECKED).since == ahead
    assert answer(report(ahead + timedelta(seconds=1)), CHECKED) == UNREADABLE


def test_no_file_means_updates_are_not_set_up(tmp_path):
    """Neither the file, nor the directory, nor a directory at all."""
    (tmp_path / "file").write_text("x")
    for path in ("update-status.json", "status/update-status.json", "file/x"):
        assert update_status.read(NOW, tmp_path / path) == Updates("missing")


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"\xff\xfe\x00",
        b"[" * 60000,
        b"9" * 6000,
        b'{"format": 1',
        b" " * update_status.LIMIT + json.dumps(REPORT).encode(),
        [],
        {},
        {**REPORT, "format": True},
        {**REPORT, "format": 0},
        {**REPORT, "last_check": None},
        {**REPORT, "last_check": {"time": CHECKED.timestamp(), "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-10-02", "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-13-02T03:00:00Z", "result": "none"}},
        {**REPORT, "last_check": {"time": "2054-10-02T03:00:00Z", "result": []}},
        {**REPORT, "last_update": "done"},
        {**REPORT, "last_update": {"outcome": "done"}},
        {**REPORT, "held_for_person": None},
        {**REPORT, "failed": "yes"},
        {**REPORT, "failed": {"release": "stewardship-v1.62.0"}},
        {**REPORT, "last_successful_check": "2054-10-02T03:00:00Z"},
        {**REPORT, "last_successful_check": {}},
        {**REPORT, "last_successful_check": {"time": CHECKED.timestamp()}},
        {**REPORT, "last_successful_check": {"time": "2054-10-02", "turn": None}},
    ],
    ids=lambda content: str(content)[:40],
)
def test_a_file_that_cannot_be_understood(answer, content):
    """Anything but the form this release knows is unreadable, never an error."""
    assert answer(content) == UNREADABLE


def test_a_file_that_is_not_a_plain_readable_file(tmp_path):
    """A link is not followed, a pipe is not waited for, and a directory or
    a file it may not read is no more than unreadable."""
    path = tmp_path / "update-status.json"
    real = tmp_path / "real.json"
    real.write_text(json.dumps(REPORT))
    path.symlink_to(real)
    assert update_status.read(NOW, path) == UNREADABLE
    path.unlink()
    path.mkdir()
    assert update_status.read(NOW, path) == UNREADABLE
    path.rmdir()
    os.mkfifo(path)
    assert update_status.read(NOW, path) == UNREADABLE


def test_a_refused_read_is_unreadable(monkeypatch, tmp_path):
    """The directory's owner or mode may not let the portal in."""

    def refused(*_):
        raise PermissionError("no")

    monkeypatch.setattr(update_status.os, "open", refused)
    assert update_status.read(NOW, tmp_path) == UNREADABLE


@pytest.mark.parametrize(
    ("updater", "version"),
    [
        ({"release": "stewardship-v2.0.0"}, "2.0.0"),
        ({"release": MARKUP}, None),
        ({"release": 2}, None),
        ({}, None),
        ("stewardship-v2.0.0", None),
        (None, None),
    ],
)
def test_a_newer_form_names_its_updaters_release(answer, updater, version):
    """Nothing else of a form this release does not know is read (HT-R-031)."""
    found = answer({"format": 2, "updater": updater, "last_check": MARKUP})
    assert found == Updates("newer", version)


def test_no_text_of_the_files_own_gets_out(answer):
    """A release is a version number and a step a plain word, or nothing;
    an unknown field is passed over."""
    failed = {**FAILED, "release": MARKUP, "step": MARKUP}
    last = {**LAST, "to": MARKUP, "message": MARKUP}
    report = {**REPORT, "failed": failed, "last_update": last, "added": MARKUP}
    found = answer(report)
    assert found.trouble == Trouble("failed", BROKE)
    assert MARKUP not in repr(found)
    for name in ("stewardship-v1.2.3\n", "stewardship-v1.2", "sync-v1.2.3", "1.2.3"):
        failed = {**FAILED, "release": name}
        assert answer({**REPORT, "failed": failed}).trouble.version is None
