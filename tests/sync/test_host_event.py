"""``parishkit-sync host-event``: a contract with every later updater (the
deployment spec's "The image's commands for the host")."""

import io
import json
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError

from parishkit.sync import audit
from parishkit.sync.audit import hostevents
from parishkit.sync.audit.management.commands import host_event
from parishkit.sync.audit.models import AuditRecord

pytestmark = pytest.mark.django_db

EVENT = {
    "format": 1,
    "event": "update.rolled_back",
    "id": "0123456789abcdef",
    "time": "2027-02-03T04:05:06Z",
    "from": "sync-v0.0.1",
    "to": "sync-v0.0.2",
    "updater": "sync-v0.0.2",
    "step": "health check",
    "message": "Sync 0.0.2 did not answer.",
    "held": True,
}


@pytest.fixture
def send(monkeypatch):
    """Send bytes, or an event with changes (None takes a field out)."""

    def run(raw=None, **changes):
        if raw is None:
            event = {k: v for k, v in (EVENT | changes).items() if v is not None}
            raw = json.dumps(event).encode()
        stdin = SimpleNamespace(buffer=io.BytesIO(raw))
        monkeypatch.setattr(host_event.sys, "stdin", stdin)
        out = io.StringIO()
        try:
            call_command("host_event", stdout=out)
        except CommandError as error:
            assert out.getvalue() == ""
            return error.returncode, str(error)
        (line,) = out.getvalue().splitlines()
        return 0, json.loads(line)

    return run


@pytest.mark.parametrize(
    "event, outcome",
    [
        ("update.done", "ok"),
        ("update.failed", "failed"),
        ("update.rolled_back", "rolled_back"),
    ],
)
def test_each_event_is_one_audit_record(send, event, outcome):
    """Every field of format 1 is kept, and the answer says what was done."""
    assert send(event=event) == (
        0,
        {
            "format": 1,
            "event": event,
            "id": EVENT["id"],
            "recorded": True,
            "ignored": [],
        },
    )
    record = AuditRecord.objects.get()
    assert (record.action, record.actor, record.outcome) == (event, "host", outcome)
    assert record.target == "sync-v0.0.2"
    assert record.details == {
        k: v for k, v in EVENT.items() if k not in ("format", "event")
    }


def test_an_event_sent_twice_is_recorded_once(send):
    """The second is a success too, so an updater that never saw the first
    answer stops sending. Another event of the same run is its own."""
    assert send()[1]["recorded"] is True
    status, answer = send(message="sent again")
    assert (status, answer["recorded"]) == (0, False)
    assert send(event="update.failed")[1]["recorded"] is True
    assert send(id="another")[1]["recorded"] is True
    assert AuditRecord.objects.count() == 3


def test_a_newer_updaters_extra_fields_are_named_and_left_out(send):
    """The event is recorded all the same; the extra fields' values are
    nowhere, and the answer names them."""
    status, answer = send(parish_note="x", attempts=[1, {"deep": None}])
    assert status == 0
    assert answer["ignored"] == ["attempts", "parish_note"]
    assert set(AuditRecord.objects.get().details) == set(EVENT) - {"format", "event"}


def test_an_unknown_fields_name_never_loses_the_record(send):
    """Whatever its form: the answer shows its first 40 characters."""
    odd = {"Odd-Name": 1, "": 2, "é\n": 3, "x" * 5000: 4}
    status, answer = send(**odd)
    assert (status, answer["recorded"]) == (0, True)
    assert answer["ignored"] == ["", "Odd-Name", "x" * 40, "é\n"]
    assert set(AuditRecord.objects.get().details) == set(EVENT) - {"format", "event"}


def test_32_fields_are_taken_format_and_event_among_them(send):
    """One more is refused (test_a_malformed_event_is_refused_whole)."""
    status, answer = send(**{f"extra{n}": n for n in range(32 - len(EVENT))})
    assert status == 0 and len(answer["ignored"]) == 32 - len(EVENT)


def test_a_record_of_anothers_is_not_this_event(send):
    """Only what the host recorded counts as recorded."""
    details = {"id": EVENT["id"]}
    audit.record(EVENT["event"], actor="a@example.org", details=details)
    assert send()[1]["recorded"] is True


def test_the_look_and_the_write_are_one_transaction(send):
    """Two updaters' calls at once then record it once: whoever looks holds
    the write lock (the settings' IMMEDIATE) until it has written."""
    from django.db import connection

    blocks = []

    def watch(execute, sql, params, many, context):
        if "sync_audit" in sql or sql.startswith("SAVEPOINT"):
            kind = sql.split()[0]
            blocks.append((kind, len(connection.savepoint_ids)))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(watch):
        assert send()[0] == 0
    inside = len(connection.savepoint_ids) + 1
    assert ("SELECT", inside) in blocks and ("INSERT", inside) in blocks


def test_only_what_a_record_needs_is_needed(send):
    """An updater that does not know the rest leaves it out."""
    gone = dict.fromkeys(["from", "updater", "step", "message", "held"])
    assert send(**gone)[0] == 0
    assert AuditRecord.objects.get().details == {
        "id": EVENT["id"],
        "time": EVENT["time"],
        "to": EVENT["to"],
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"format": 2},
        {"format": 2, "event": 7, "Odd-Name": 1},
        {"event": "update.paused"},
        {"event": "Update paused!"},
    ],
    ids=["format", "format, all else changed", "event", "an event's odd name"],
)
def test_what_came_after_this_release_has_a_status_of_its_own(send, changes):
    """4: nothing is recorded, and sending it again cannot help."""
    status, _ = send(**changes)
    assert status == 4
    assert not AuditRecord.objects.exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"format": None},
        {"format": "1"},
        {"format": True},
        {"format": 0},
        {"event": None},
        {"event": ["update.done"]},
        {"id": None},
        {"id": ""},
        {"id": "a" * 65},
        {"id": "a\n"},
        {"time": None},
        {"time": "2027-02-03 04:05:06"},
        {"time": "2027-2-3T04:05:06Z"},
        {"to": None},
        {"to": "<script>"},
        {"to": "v" * 65},
        {"from": 3},
        {"step": "a\x1b[31m"},
        {"message": ["no text"]},
        {"held": "yes"},
        {f"extra{n}": n for n in range(33 - len(EVENT))},
    ],
    ids=lambda changes: str(changes)[:30],
)
def test_a_malformed_event_is_refused_whole(send, changes):
    """2, with nothing recorded and nothing of the event in the words."""
    status, words = send(**changes)
    assert status == 2
    assert not AuditRecord.objects.exists()
    assert "script" not in words and "\x1b" not in words


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"\xff",
        b'{"format": 1, "format": 1}',
        b'{"format": NaN}',
        b"[" * 10_000,
        b'{"format": ' + b"9" * 5000 + b"}",
        b" " * hostevents.LARGEST + b"{}",
    ],
    ids=["empty", "list", "bytes", "twice", "nan", "deep", "long number", "large"],
)
def test_what_is_not_one_small_json_object_is_refused(send, raw):
    """Each is 2, never a traceback."""
    assert send(raw)[0] == 2


def test_the_largest_event_is_taken(send):
    """The limit is the whole event's, exactly."""
    raw = json.dumps(EVENT).encode()
    assert send(raw + b" " * (hostevents.LARGEST - len(raw)))[0] == 0


def test_a_message_is_one_printable_line_cut_to_its_length(send):
    """Words for a person are shortened, never a reason to lose the record."""
    assert send(message="a\n\x1b[2Jb\ud800" + "c" * 3000)[0] == 0
    message = AuditRecord.objects.get().details["message"]
    assert message.startswith("a [2Jb c") and message.endswith("c…")
    assert len(message) == hostevents.MESSAGE_LENGTH


def test_a_database_that_cannot_be_used_is_worth_another_try(send, monkeypatch):
    """1, which the updater may send again."""

    def locked(raw):
        raise OperationalError("database is locked")

    monkeypatch.setattr(hostevents, "receive", locked)
    status, words = send()
    assert status == 1 and "database is locked" in words


def test_an_event_that_cannot_be_read_is_worth_another_try(monkeypatch):
    """1: what failed is the input, not the event."""

    def broken(size):
        raise OSError(5, "Input/output error")

    stdin = SimpleNamespace(buffer=SimpleNamespace(read=broken))
    monkeypatch.setattr(host_event.sys, "stdin", stdin)
    with pytest.raises(CommandError, match="Input/output error") as error:
        call_command("host_event")
    assert error.value.returncode == 1


@pytest.mark.django_db(transaction=True)
def test_the_record_outlasts_a_power_cut(send):
    """Outside a test's transaction the command flushes its commit."""
    from django.db import connection

    try:
        assert send()[0] == 0
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA synchronous")
            assert cursor.fetchone() == (2,)
    finally:
        connection.close()
