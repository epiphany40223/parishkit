"""The step's events and the bounded reader (jobs spec, Progress protocol;
#2214 task 3.1). The reader takes a step for hostile."""

import json
import math

import pytest

from parishkit.sync.jobs import protocol
from parishkit.sync.jobs.protocol import (
    MAX_DEPTH,
    MAX_LINE,
    Change,
    Counts,
    Heartbeat,
    Log,
    Malformed,
    Progress,
    Reader,
    Result,
    encode,
    scrub,
)

EVERY_KIND = [
    Progress("Reading", 1, None, "pages", "Page 1"),
    Log(20, "Zoë said “hi”\nthen left", {"deep": [{"x": 1.5}]}),
    Counts(1, 2, 3, 4, 5),
    Heartbeat(),
    Change("Add", "zoe@example.org", "New"),
    Result("succeeded", "Done.", ""),
]
BEAT = encode(Heartbeat())


@pytest.fixture
def told():
    """What the reader reported."""
    return []


@pytest.fixture
def reader(told):
    """A reader that reports to ``told``."""
    return Reader(told.append)


def line(**fields):
    """A line as a hostile step could write it."""
    return json.dumps(fields).encode() + b"\n"


def log(**changes):
    """A log event's line."""
    return line(**{"event": "log", "level": 20, "msg": "x", "fields": {}, **changes})


def test_every_event_arrives_as_it_was_sent(reader, told):
    """Also when its bytes come one at a time, characters cut in half."""
    sent = b"".join(map(encode, EVERY_KIND))
    assert Reader(told.append).feed(sent) == EVERY_KIND
    got = [event for at in range(len(sent)) for event in reader.feed(sent[at : at + 1])]
    assert got == EVERY_KIND
    reader.close()
    assert reader.result == EVERY_KIND[-1]
    assert told == []
    assert {type(event) for event in EVERY_KIND} == set(protocol.EVENTS.values())


@pytest.mark.parametrize(
    "bad",
    [
        b"hello\n",
        b"\xff\xfe\n",
        '{"event":"heartbeat"}\n'.encode("utf-16"),
        b"[]\n",
        b"null\n",
        b'{"event":["log"]}\n',
        line(event="shutdown"),
        line(event="heartbeat", extra=1),
        line(event="heartbeat", self=1),
        line(event="counts", added=1),
        b"[" * 60_000 + b"\n",
        b'{"event":"log","level":20,"msg":"x","fields":' + b'{"a":' * 9000 + b"\n",
        log(fields={"a": math.nan}),
        log(fields={"a": -math.inf}),
        b'{"event":"log","level":20,"msg":"x","fields":{"a":1e999}}\n',
        log().replace(b"20", b"9" * 5000),
        log(level=51),
        log(level=True),
        log(level="20"),
        log(msg=None),
        log(fields=[]),
        line(event="result", status="fine", summary="", reason=""),
        line(event="result", status=[], summary="", reason=""),
        *(
            line(event="result", status="failed", summary="", reason="", crashed=bad)
            for bad in (1, "yes", None)
        ),
        *(
            line(event="progress", phase="", done=done, total=1, unit="", message="")
            for done in (-1, 1.0, "1", None, 2**53 + 1)
        ),
    ],
)
def test_a_bad_line_costs_only_itself(reader, told, bad):
    """It is described without its contents, and the next one is read."""
    assert reader.feed(BEAT + bad + BEAT)[0] == Heartbeat()
    assert reader.feed(BEAT) == [Heartbeat()]
    assert reader.result is None
    assert told and all(text.startswith("Skipped a line") for text in told)
    assert not any("hello" in text or "shutdown" in text for text in told)


def test_a_deeply_nested_field_is_refused(reader, told):
    """Python reads hundreds of levels, which would break what comes after."""

    def nested(levels):
        """Lists in lists."""
        value = 1
        for _ in range(levels):
            value = [value]
        return {"a": value}

    assert reader.feed(log(fields=nested(MAX_DEPTH - 1))) != []
    assert reader.feed(log(fields=nested(MAX_DEPTH + 1))) == []
    assert reader.feed(log(fields=nested(400))) == []
    assert len(told) == 2


def test_a_huge_line_is_never_kept(reader, told):
    """It is skipped to its end, however long, and reported once."""
    for _ in range(100):
        assert reader.feed(b"x" * MAX_LINE) == []
        assert len(reader._line) <= MAX_LINE
    assert reader.feed(b"x\n" + BEAT) == [Heartbeat()]
    assert told == ["Skipped a line from the job: it is too long."]
    # The longest allowed.
    padded = BEAT[:-1] + b" " * (MAX_LINE - len(BEAT) + 1)
    assert len(padded) == MAX_LINE
    assert reader.feed(padded + b"\n" + padded + b" \n") == [Heartbeat()]


def test_a_cut_line(reader, told):
    """At the end it is reported. An empty line, which ends one the step was
    interrupted in, is nothing by itself."""
    assert reader.feed(BEAT[:9] + b"\n" + BEAT + b"\n\n" + BEAT[:5]) == [Heartbeat()]
    assert len(told) == 1
    reader.close()
    assert told[1:] == ["Skipped a line from the job: it was cut short."]


def test_nothing_counts_after_the_result(reader, told):
    """The first result stands, whatever a second one says."""
    failed = Result("failed", "", "No.")
    assert reader.feed(encode(failed)) == [failed]
    assert reader.feed(encode(EVERY_KIND[-1]) + BEAT) == []
    assert reader.result == failed
    assert len(told) == 2 and all("after the result" in text for text in told)


def test_a_change_that_loses_something_takes_the_place_of_another(reader):
    """As long as there is one, and each that isn't listed is counted."""
    add, remove = (encode(Change("x", "y", "", loses)) for loses in (False, True))
    reader._left[Change] = 3
    got = reader.feed(remove + add * 4 + remove * 4)
    assert [event.loses for event in got] == [True, False, False, True, True]
    assert (reader.displaced, reader.dropped[Change]) == (2, 6)


def test_a_flood_is_bounded(reader, told, monkeypatch):
    """Logs and changes past their limits are dropped and counted, as are
    the reports of bad lines. The rest, and the result, still arrive."""
    assert reader._left == {
        Log: protocol.MOST_LOGS,
        Change: protocol.MOST_CHANGES,
    }
    reader._left = {Log: 3, Change: 2}
    events = reader.feed(
        log() * 10 + encode(EVERY_KIND[4]) * 10 + b"bad\n" * 50 + encode(EVERY_KIND[-1])
    )
    assert [type(event) for event in events] == [Log] * 3 + [Change] * 2 + [Result]
    assert len(told) == protocol.MOST_PROBLEMS
    reader.close()
    assert told[protocol.MOST_PROBLEMS :] == [
        "Skipped 30 more lines from the job that Sync can't read.",
        "Dropped 7 log events: the job sent too many.",
        "Dropped 8 change events: the job sent too many.",
    ]


def test_logs_are_bounded_by_size_too(reader, told):
    """Few but huge ones would fill the log table. The result, which says
    where a job crashed, always arrives."""
    big = log(msg="x" * 8000, fields={"a": "x" * 50_000})
    most = protocol.MOST_LOG_BYTES // (len(big) - 1)
    assert len(reader.feed(big * (most + 5))) == most
    assert reader.feed(big) == []
    crashed = Result("failed", "", "No.", "sync/worker.py:1 in run", crashed=True)
    assert reader.feed(encode(crashed)) == [crashed] and reader.result == crashed
    reader.close()
    assert told == ["Dropped 6 log events: the job sent too many."]


def test_text_is_cut_and_made_storable(reader):
    """SQLite refuses a lone surrogate, which JSON can spell."""
    (event,) = reader.feed(log(msg="\udcff" + "x" * 9000, fields={"a": "\ud800"}))
    assert event.msg.startswith("\\udcffxx")
    assert len(event.msg) == protocol.TEXT["msg"] and event.msg.endswith("…")
    assert event.fields == {"a": "\\ud800"}


def test_a_log_event_always_fits_a_line(reader):
    """Its fields are left out when they don't; the message stays, also one
    whose every character JSON has to escape."""
    event = Log(20, "\x01" * 9000, {"rows": ["x" * 1000] * 100})
    assert len(encode(event)) <= MAX_LINE + 1
    (got,) = reader.feed(encode(event))
    assert got.msg == event.msg and got.fields == protocol.NO_FIELDS


def test_a_wrong_event_cannot_be_built():
    """So a module's mistake shows where it is made, without the value."""
    with pytest.raises(Malformed) as caught:
        Counts(1, 2, 3, 4, -98765)
    assert "errors" in str(caught.value) and "98765" not in str(caught.value)


def test_scrub_replaces_secrets_at_any_depth():
    """In the order given, in names too."""
    found = scrub({"abcdef": ["x abcdefgh y", 3, None]}, ["abcdefgh", "abcdef"])
    assert found == {"[redacted]": ["x [redacted] y", 3, None]}
