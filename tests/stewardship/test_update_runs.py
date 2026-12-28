"""Which runs of the server's updater System logs keeps, and that each is kept once
(#3214; ``update_status.runs`` and ``jobs.update_runs``).

The rules run on a small double of the audit events; the real records, under the
worker's login, are in ``database/test_update_runs_postgresql.py``, and what the
real updater writes is in ``host/test_status_mount.py``.
"""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_status
from parishkit.stewardship.audit.schemas import ActorKind, ContextKind, sanitize
from parishkit.stewardship.jobs import update_runs
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.update_status import Run

NOW = datetime(2054, 10, 2, 7, tzinfo=UTC)
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
OLD, NEW = "stewardship-v1.60.0", "stewardship-v1.61.0"


def stamp(moment):
    """A time as the updater writes it."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def update(outcome, at=NOW, **fields):
    """The file's fields after an update that ended ``at``."""
    last = {"time": stamp(at), "from": OLD, "to": NEW, "outcome": outcome}
    return {
        "last_check": {"time": stamp(at), "result": outcome},
        "last_update": last | {"step": None, "message": "<b>secret</b>"} | fields,
    }


def check(result, at=NOW, **fields):
    """The file's fields after a check that ended ``at``."""
    return {"last_check": {"time": stamp(at), "result": result}, **fields}


def mark(outcome, at=NOW, release=NEW):
    """The file's mark on a release."""
    fields = {"release": release, "time": stamp(at), "step": "health"}
    return {"failed": fields | {"outcome": outcome}}


def worked(at):
    """The file's last check that worked."""
    return {"last_successful_check": {"time": stamp(at), "turn": None}}


class Events:
    """The audit events, as far as ``update_runs`` asks for them."""

    def __init__(self, rows):
        self.rows = rows

    def filter(self, event_type__in=None, created_at__lte=None, **wanted):
        """The rows that match."""
        rows = self.rows
        if created_at__lte is not None:
            rows = [row for row in rows if row["created_at"] <= created_at__lte]
        if event_type__in is not None:
            rows = [row for row in rows if row["event_type"] in event_type__in]
        after = wanted.pop("created_at__gt", None)
        if after is not None:
            rows = [row for row in rows if row["created_at"] > after]
        for name, value in wanted.items():
            rows = [row for row in rows if row[name] == value]
        return Events(rows)

    def exists(self):
        """Whether any is left."""
        return bool(self.rows)

    def count(self):
        """How many are left."""
        return len(self.rows)

    def order_by(self, order):
        """Newest first, the only order asked for."""
        assert order == "-created_at"
        rows = sorted(self.rows, key=lambda row: row["created_at"], reverse=True)
        return Events(rows)

    def values_list(self, *names):
        """Some columns."""
        return Events([tuple(row[name] for name in names) for row in self.rows])

    def first(self):
        """The first row, or None."""
        return self.rows[0] if self.rows else None


class Site:
    """One site of a version: the updater's file, its clock and its records."""

    def __init__(self, path):
        self.path, self.now, self.rows = path, NOW, []

    def report(self, *fields):
        """The updater writes its file, whole."""
        content = {"format": 1, "held_for_person": False}
        for each in fields:
            content |= each
        self.path.write_text(json.dumps(content))

    def record(self, action, *, actor_kind, subject_id, context):
        """``record_action``, which takes only what the schema admits."""
        assert actor_kind is ActorKind.SYSTEM
        row = {"event_type": action.value, "subject_id": subject_id}
        context = sanitize(ContextKind.ACTION, context)
        self.rows.append(row | {"created_at": self.now, "context": context})

    def look(self, times=1, every=MINUTE):
        """The collector's look, ``times`` times; the kinds newly recorded."""
        before = len(self.rows)
        for _ in range(times):
            update_runs.record_update_runs()
            self.now += every
        names = [row["event_type"] for row in self.rows[before:]]
        return [name.removeprefix("server_update_") for name in names]


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A site that runs 1.61.0."""
    site = Site(tmp_path / "update-status.json")
    monkeypatch.setattr(update_status, "FILE", site.path)
    monkeypatch.setattr(update_status, "VERSION", "1.61.0")
    monkeypatch.setattr(update_runs, "require_work_order", lambda: None)
    monkeypatch.setattr(update_runs, "database_now", lambda: site.now)
    monkeypatch.setattr(update_runs, "record_action", site.record)
    monkeypatch.setattr(update_runs.AuditEvent, "objects", Events(site.rows))
    return site


@pytest.fixture
def before(site, monkeypatch):
    """The same site while it still runs 1.60.0."""
    monkeypatch.setattr(update_status, "VERSION", "1.60.0")
    return site


def test_an_update_is_recorded_once(site):
    """With its versions and its time, and none of the file's own text; not again
    at the next looks, nor after later checks that found nothing."""
    site.report(update("done"))
    assert site.look(times=5) == ["installed"]
    assert site.rows[0]["context"] == {
        "update_from": "1.60.0",
        "update_to": "1.61.0",
        "update_time": stamp(NOW),
    }
    site.report(update("done"), check("none", NOW + DAY))
    site.now += DAY
    assert site.look(times=3) == []
    # A database put back to before it lost the record.
    site.rows.clear()
    assert site.look(times=3) == ["installed"]


@pytest.mark.parametrize("result", ["none", "deferred", "done", "new word"])
def test_what_is_ordinary_is_not_recorded(site, result):
    """Nothing to install, put off, or never an update at all."""
    site.report(check(result))
    assert site.look() == []


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ([mark("rolled back")], "rolled_back"),
        ([mark("rolled back", release="stewardship-v1.59.0")], "failed"),
        ([mark("failed, then rolled back from")], "failed"),
        ([mark("left for a person"), {"held_for_person": True}], "unsettled"),
        ([], "failed"),
    ],
)
@pytest.mark.parametrize("outcome", ["failed", "interrupted", "new word"])
def test_an_update_that_did_not_finish(before, fields, kind, outcome):
    """By what the server did then. Told once, also when the file tells it
    otherwise later on, as after a person settled it."""
    before.report(update(outcome, step="start_background"), *fields)
    assert before.look(times=3) == [kind]
    context = before.rows[0]["context"]
    assert context["update_step"] == "start_background"
    assert (context["update_from"], context["update_to"]) == ("1.60.0", "1.61.0")
    settled = mark("failed, then rolled back from")
    before.report(update(outcome), check("none", NOW + HOUR), settled)
    assert before.look(times=3) == []


def test_a_version_that_does_not_run_is_not_said_to_be_installed(before):
    before.report(update("done"))
    assert before.look() == []


def test_a_person_going_back_is_recorded_beside_the_update(site, monkeypatch):
    """Two events, in the order they happened, though read at once."""
    monkeypatch.setattr(update_status, "VERSION", "1.60.0")
    back = mark("rolled back from", NOW + MINUTE)
    failed = update("failed", NOW)
    site.report(failed, check("done", NOW + MINUTE), back)
    assert site.look(times=3) == ["failed", "went_back"]
    assert site.rows[1]["context"] == {
        "update_from": "1.61.0",
        "update_to": "1.60.0",
        "update_time": stamp(NOW + MINUTE),
    }


@pytest.mark.parametrize("result", ["refused", "abandoned", "interrupted", "failed"])
def test_checks_that_stop_get_one_record_a_day(before, result):
    """The timer tries again every quarter of an hour, and each try has a time of
    its own. The night's last one stays in the file until the next night."""
    waiting = {"waiting": {"release": NEW, "why": "<b>secret</b>"}}
    for night in range(3):
        told = []
        for quarter in range(12):
            before.now = NOW + night * DAY + quarter * 15 * MINUTE
            before.report(check(result, before.now, **waiting))
            told += before.look()
        assert told == ["stopped"]
        assert before.look(times=24 * 60) == []
    context = {"update_to": "1.61.0", "update_time": stamp(NOW)}
    assert before.rows[0]["context"] == context


def test_a_held_site_is_recorded_once_however_long_it_waits(before):
    """The refusals of the nights after say only that it is still held."""
    held = {"held_for_person": True}
    before.report(update("failed"), held)
    assert before.look() == ["unsettled"]
    for night in range(1, 4):
        before.now = NOW + night * DAY
        before.report(update("failed"), check("refused", before.now), held)
        assert before.look(times=2) == []


def test_an_update_cut_short_by_a_power_cut_is_still_told(before):
    """The updater was killed, so only the next run's refusal tells of it."""
    before.report(check("refused"), {"held_for_person": True})
    assert before.look(times=3) == ["unsettled"]
    assert before.rows[0]["context"] == {"update_time": stamp(NOW)}


def test_a_second_hold_is_told_although_the_first_was_settled_unseen(before):
    """A person's settling leaves no record, but a check that worked since shows it:
    a held site refuses before it looks for a release."""
    held = {"held_for_person": True}
    before.report(update("failed"), held, worked(NOW - MINUTE))
    assert before.look() == ["unsettled"]
    before.now = NOW + 30 * DAY
    settled = mark("failed, then rolled back from")
    before.report(
        update("failed"), check("none", before.now), worked(before.now), settled
    )
    assert before.look() == []
    # The next update is killed, so only the refusals after it tell of it.
    last = worked(before.now - MINUTE)
    for night in range(31, 34):
        before.now = NOW + night * DAY
        before.report(update("failed"), check("refused", before.now), last, held)
        assert before.look(times=2) == (["unsettled"] if night == 31 else [])


def test_a_version_that_runs_is_not_said_to_be_missing(site):
    """The update finished, but its record could not be removed, so the next check is
    refused and still names that release."""
    site.report(check("refused", waiting={"release": NEW}))
    assert site.look() == ["stopped"]
    assert site.rows[0]["context"] == {"update_time": stamp(NOW)}


@pytest.mark.parametrize("kind", ["stopped", "unsettled"])
def test_a_record_from_a_clock_that_ran_ahead_silences_nothing(before, kind):
    """For a year the clock's date would be the newest."""
    held = {"held_for_person": kind == "unsettled"}
    before.now = NOW + 365 * DAY
    before.report(check("refused", before.now), held)
    assert before.look() == [kind]
    for _ in range(update_runs.MOST):
        before.rows.append(before.rows[0] | {"subject_id": None})
    before.now = NOW
    before.report(check("refused", NOW), held)
    assert before.look(times=3) == [kind]


class Unpadded(datetime):
    """A time whose ``strftime`` writes the year as Linux does."""

    def strftime(self, form):
        """The year without its leading zeros."""
        return super().strftime(form.replace("%Y", str(self.year)))


@pytest.mark.parametrize("year", [1, 999, 2054])
def test_a_year_is_written_with_four_digits(year):
    """On every system, or the record's check would refuse it at each look."""
    fields = Run("failed", Unpadded(year, 1, 2, 3, 4, 5, tzinfo=UTC)).fields()
    assert fields == {"update_time": f"{year:04}-01-02T03:04:05Z"}
    assert sanitize(ContextKind.ACTION, fields) == fields


@pytest.mark.parametrize("held", [False, True])
def test_the_first_year_of_all_is_no_error(before, held):
    """No time in the file is subtracted from past the first one there is."""
    before.report(check("refused"), {"held_for_person": held})
    assert len(before.look()) == 1
    first = {"time": "0001-01-01T00:00:00Z"}
    fields = check("refused") | {"last_check": first | {"result": "refused"}}
    before.report(fields, {"held_for_person": held, "last_successful_check": first})
    assert before.look() == []


def test_a_file_that_keeps_changing_does_not_fill_the_log(before, caplog):
    """A wrong clock, or somebody who writes the file: ``MOST`` a day, which the
    process log says once, and the run that is there when the day is over is
    recorded then."""
    caplog.set_level(logging.WARNING, logger=update_runs.__name__)
    for minute in range(300):
        before.report(update("failed", NOW - minute * HOUR))
        before.look()
    assert len(before.rows) == update_runs.MOST
    (line,) = caplog.records
    printed = json.loads(SafeJsonFormatter().format(line))
    assert printed["level"] == "WARNING"
    assert printed["extra"] == {"failure_kind": "update_runs_limited"}
    before.now += DAY
    assert before.look(times=3) == ["failed"]


def test_a_time_to_come_waits(site):
    """From a clock since put back. A check to come makes the file unusable."""
    ahead = NOW + HOUR
    site.report(update("done", ahead), check("none"))
    assert site.look() == []
    site.now = ahead
    assert site.look(times=2) == ["installed"]
    site.report(update("done", ahead + DAY))
    assert site.look() == []


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"[]",
        b"[" * 60000,
        b" " * (update_status.LIMIT + 1),
        json.dumps({"format": 2, "last_update": {}}).encode(),
        json.dumps({"format": 1, "held_for_person": False} | check(1)).encode(),
    ],
)
def test_a_file_that_cannot_be_used_records_nothing(site, content):
    site.path.write_bytes(content)
    assert site.look() == []
    site.path.unlink()
    assert site.look() == []


def test_no_text_of_the_files_own_is_recorded(before):
    """What is no version or plain word is left out; the failure is still told."""
    text = "<script>"
    odd = {"from": text, "to": 7, "step": text}
    before.report(update("failed", **odd), {"waiting": text, "failed": {}})
    assert before.look() == ["failed"]
    assert before.rows[0]["context"] == {"update_time": stamp(NOW)}
    assert update_status.runs(NOW, before.path) == (Run("failed", NOW),)
