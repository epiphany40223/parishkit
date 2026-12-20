"""Messages, the install log, untrusted values and setup-code scrubbing."""

import errno
import io
import json
import secrets
import sys

import pytest

from parishkit.hosttools import output

from .neutral import EXAMPLE

NOON = 1_796_385_600  # 2026-12-04T12:00:00Z
# The log as messages name it, as a product's layout gives it: one that
# is not Sync's (``neutral``), whose tools' words are their own.
LOG_NAME = EXAMPLE.log_name
# A setup code's random bytes, as a product's codes have them: 32, which
# ``output.SETUP_CODE``'s shape matches. Each product's own tests tie the
# codes it issues to that shape.
TOKEN_BYTES = 32


def test_untrusted_values_are_shown_plain():
    assert output.shown("plain value") == "plain value"
    assert output.shown("a\nfake line") == "a\\x0afake line"
    assert output.shown("\x1b[2Jcleared") == "\\x1b[2Jcleared"
    assert output.shown("abc\u202edcba") == "abc\\u202edcba"
    assert output.shown("back\\slash") == "back\\\\slash"
    assert output.shown("\U000e0041tag") == "\\U000e0041tag"


def test_a_long_value_is_cut_saying_how_long_it_was():
    assert output.shown("x" * 10, limit=4) == "xxxx... (10 characters)"
    assert output.shown("x" * 4, limit=4) == "xxxx"
    # Cut in characters of the value, before escaping: no escape is split,
    # and the length said is the value's.
    assert output.shown("\x01" * 60, limit=4) == "\\x01" * 4 + "... (60 characters)"


def test_timestamps_are_utc():
    assert output.timestamp(NOON) == "2026-12-04T12:00:00Z"
    assert output.timestamp(NOON + 0.9) == "2026-12-04T12:00:00Z"


def test_a_backups_stamp_is_utc_to_the_second_with_no_colon():
    # The host-tooling spec's backup names: sync-%Y%m%dT%H%M%SZ.sqlite3.
    assert output.stamp(NOON) == "20261204T120000Z"
    assert output.stamp(NOON + 0.9) == "20261204T120000Z"


def test_anything_shaped_like_a_setup_code_is_scrubbed():
    code = secrets.token_urlsafe(TOKEN_BYTES)
    scrub = output.Scrubber()
    text = f"enter this one-time setup code:\n\n    {code}\n\nIt works once."
    assert code not in scrub(text)
    assert scrub(text).count(output.SCRUBBED) == 1
    # Longer and shorter runs of the same alphabet are not codes.
    assert scrub("a" * 44) == "a" * 44
    assert scrub("a" * 42) == "a" * 42


def test_a_code_it_saw_is_scrubbed_whatever_its_shape():
    scrub = output.Scrubber()
    scrub.saw("short-code")
    scrub.saw("")  # ignored: an empty code would match everywhere
    assert scrub("the code short-code, again short-code") == (
        f"the code {output.SCRUBBED}, again {output.SCRUBBED}"
    )


class Log:
    """The install log, as a list of the lines written to it."""

    def __init__(self):
        self.lines = []

    def __call__(self, line):
        self.lines.append(line)


def test_a_message_reaches_the_terminal_whole_and_the_log_scrubbed():
    code = secrets.token_urlsafe(TOKEN_BYTES)
    terminal, log = io.StringIO(), Log()
    out = output.Output(lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME)
    out.say(f"Setup code:\n    {code}")
    assert terminal.getvalue() == f"Setup code:\n    {code}\n"
    assert log.lines == [
        "2026-12-04T12:00:00Z Setup code:\n",
        f"2026-12-04T12:00:00Z     {output.SCRUBBED}\n",
    ]


def test_a_message_recorded_reaches_the_log_alone_scrubbed():
    code = secrets.token_urlsafe(TOKEN_BYTES)
    terminal, log = io.StringIO(), Log()
    out = output.Output(lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME)
    out.record(f"Asked: the code {code}?")
    assert terminal.getvalue() == ""
    assert log.lines == [f"2026-12-04T12:00:00Z Asked: the code {output.SCRUBBED}?\n"]
    # Without a log it goes nowhere.
    output.Output(lambda: NOON, terminal=terminal).record("lost")
    assert terminal.getvalue() == ""


def test_without_a_log_messages_reach_the_terminal_only():
    terminal = io.StringIO()
    output.Output(lambda: NOON, terminal=terminal).say("hello")
    assert terminal.getvalue() == "hello\n"


def test_the_terminal_is_standard_output_by_default(capsys):
    output.Output(lambda: NOON).say("to stdout")
    assert capsys.readouterr().out == "to stdout\n"


class Gone:
    """A terminal whose reader has gone (or that fails another way)."""

    def __init__(self, error, closed=False):
        self.error = error
        self.closed = closed
        self.writes = 0

    def write(self, text):
        self.writes += 1
        raise self.error

    def flush(self):
        raise self.error


@pytest.mark.parametrize(
    "error",
    [
        BrokenPipeError(),
        ConnectionResetError(),
        OSError(errno.EIO, "EIO"),
        OSError(errno.ENXIO, "ENXIO"),
    ],
)
def test_a_terminal_that_has_gone_is_not_fatal(error):
    log, gone = Log(), Gone(error)
    out = output.Output(lambda: NOON, log=log, terminal=gone, log_name=LOG_NAME)
    out.say("still logged")
    out.say("and again")
    # Written to once only: after the failure the terminal is left alone.
    assert gone.writes == 1
    assert log.lines == [
        "2026-12-04T12:00:00Z still logged\n",
        "2026-12-04T12:00:00Z and again\n",
    ]


def test_standard_output_that_has_gone_is_dropped(monkeypatch):
    # So Python does not flush it again at exit and change the exit status.
    gone = Gone(BrokenPipeError())
    monkeypatch.setattr(sys, "stdout", gone)
    output.Output(lambda: NOON).say("lost")
    assert sys.stdout is None


def test_a_closed_terminal_has_gone_too():
    gone = Gone(ValueError("I/O operation on closed file"), closed=True)
    out = output.Output(lambda: NOON, log=Log(), terminal=gone, log_name=LOG_NAME)
    out.say("one")
    out.say("two")
    assert gone.writes == 1


@pytest.mark.parametrize(
    "error", [BlockingIOError(errno.EAGAIN, "EAGAIN"), ValueError("not closed")]
)
def test_another_failure_loses_one_message_and_keeps_the_terminal(error):
    # Only a reader that has gone is let go; other failures may pass.
    log, failing = Log(), Gone(error)
    out = output.Output(lambda: NOON, log=log, terminal=failing, log_name=LOG_NAME)
    out.say("one")
    out.say("two")
    assert failing.writes == 2
    assert len(log.lines) == 2


def test_a_character_the_terminal_cannot_encode_is_written_escaped():
    # As on a host whose locale is not UTF-8: the message still arrives.
    raw = io.BytesIO()
    terminal = io.TextIOWrapper(raw, encoding="latin-1", write_through=True)
    out = output.Output(lambda: NOON, terminal=terminal)
    out.say("caf\u00e9 \u2713")
    out.say("next")
    # Escaped as a whole, in ASCII.
    assert raw.getvalue() == b"caf\\xe9 \\u2713\nnext\n"


def test_an_escaped_or_cut_value_cannot_hide_a_setup_code(monkeypatch):
    # Escaping the character before a code (a newline becomes \x0a, whose
    # last character is in the code's alphabet) or cutting through it would
    # hide it from the log's scrubbing, so shown() removes it first.
    code = secrets.token_urlsafe(TOKEN_BYTES)
    assert code not in output.shown("\n" + code)
    log = Log()
    out = output.Output(
        lambda: NOON, log=log, terminal=io.StringIO(), log_name=LOG_NAME
    )
    out.say("got " + output.shown("line\n" + code))
    assert all(code not in line for line in log.lines)


def test_a_cut_through_a_setup_code_cannot_leave_part_of_it():
    # Spaces are not in the code's alphabet: the code stands on its own,
    # and the cut at 200 would otherwise leave its first ten characters.
    code = secrets.token_urlsafe(TOKEN_BYTES)
    assert code[:10] not in output.shown(" " * 190 + code)


class BrokenPipe(io.RawIOBase):
    """A byte stream whose reader has gone."""

    def writable(self):
        return True

    def write(self, data):
        raise BrokenPipeError


def test_a_reader_gone_during_an_escaped_retry_is_let_go(monkeypatch):
    # A character the encoding lacks, then a broken pipe on the retry: the
    # terminal is let go as for any other gone reader, so Python does not
    # flush it again at exit and turn the exit status into 120.
    terminal = io.TextIOWrapper(BrokenPipe(), encoding="latin-1", write_through=True)
    monkeypatch.setattr(sys, "stdout", terminal)
    log = Log()
    out = output.Output(lambda: NOON, log=log, log_name=LOG_NAME)
    out.say("check \u2713")
    assert sys.stdout is None
    out.say("still logged")
    assert [line.split(" ", 1)[1] for line in log.lines] == [
        "check \u2713\n",
        "still logged\n",
    ]


def test_a_cut_value_says_how_long_the_original_was():
    code = secrets.token_urlsafe(TOKEN_BYTES)
    assert output.shown(code + " " * 300, limit=10).endswith("(343 characters)")


# A program's output, and the messages the log failed to take.


def test_a_programs_output_reaches_the_terminal_as_it_is_and_never_the_log():
    log, terminal = Log(), io.StringIO()
    out = output.Output(lambda: NOON, log, terminal=terminal, log_name=LOG_NAME)
    code = "Q" * 43
    out.relay(f"code: {code}\nno newline".encode() + b"\xff")
    assert terminal.getvalue() == f"code: {code}\nno newline�"
    assert log.lines == []


def test_an_output_given_a_log_must_be_given_its_name():
    # The name is the product's (its Layout's log_name): no default.
    with pytest.raises(ValueError, match="given its name"):
        output.Output(lambda: NOON, log=Log())


def test_an_output_given_no_logs_name_cannot_say_what_a_log_lost():
    # It would have no name to give it; nothing is written.
    errors = io.StringIO()
    out = output.Output(lambda: NOON, terminal=io.StringIO(), errors=errors)
    out.repeat([])  # nothing lost: nothing to say
    with pytest.raises(ValueError, match="no log's name"):
        out.repeat([("first", OSError("one"))])
    with pytest.raises(ValueError, match="no log's name"):
        out.unclosed(OSError("one"))
    assert errors.getvalue() == ""


def test_the_messages_the_log_failed_to_take_are_said_again_on_standard_error():
    errors = io.StringIO()
    out = output.Output(
        lambda: NOON, terminal=io.StringIO(), errors=errors, log_name=LOG_NAME
    )
    out.repeat([])
    assert errors.getvalue() == ""
    out.repeat([("first", OSError("one")), ("second", OSError("disk full"))])
    assert errors.getvalue().splitlines() == [
        "first",
        "second",
        "The update log /var/log/parishkit/example-update.log is incomplete: "
        "the 2 messages above could not be written to it (disk full).",
    ]


def test_standard_error_that_cannot_encode_or_has_gone_is_let_go():
    raw = io.BytesIO()
    errors = io.TextIOWrapper(raw, encoding="ascii")
    out = output.Output(lambda: NOON, errors=errors, log_name=LOG_NAME)
    out.repeat([("café", OSError("full"))])
    assert raw.getvalue().splitlines()[0] == b"caf\\xe9"
    errors.close()
    out.repeat([("after", OSError("full"))])  # closed: nothing raised


def test_the_updaters_events_are_json_lines_scrubbed_with_their_fields():
    # HT-R-030: one JSON line per event, the terminal (the journal) given
    # the message as it is.
    lines, terminal = [], io.StringIO()
    code = secrets.token_urlsafe(TOKEN_BYTES)
    fields = {"product": "example", "run": "r1"}
    out = output.Events(lambda: NOON, lines.append, fields, terminal, None, LOG_NAME)
    out.say(f"code {code}", "end", step="change", outcome="failed")
    out.record("only logged", limit=5)
    out.fields["to"] = "example-v2"
    out.say("plain")
    assert terminal.getvalue() == f"code {code}\nplain\n"
    assert [line.endswith("\n") for line in lines] == [True, True, True]
    first, second, third = (json.loads(line) for line in lines)
    assert first == {
        "time": "2026-12-04T12:00:00Z",
        "product": "example",
        "run": "r1",
        "event": "end",
        "step": "change",
        "outcome": "failed",
        "from": None,
        "to": None,
        "message": f"code {output.SCRUBBED}",
    }
    # Every event has every key, in one order, its own details and then
    # the message last.
    assert list(second) == [*output.EVENT_KEYS, "limit", "message"]
    assert (second["event"], second["message"]) == ("message", "only logged")
    assert third["to"] == "example-v2"


def test_a_crit_event_is_marked_for_the_journal_alone():
    # HT-R-026: systemd reads the mark at a line's start and takes it off;
    # a person's terminal would show it.
    for journal, start in ((True, "<2>"), (False, "")):
        lines, terminal = [], io.StringIO()
        out = output.Events(
            lambda: NOON, lines.append, {}, terminal, None, LOG_NAME, journal
        )
        out.say("nobody knows", "notify", priority=output.CRIT)
        out.say("plain")
        assert terminal.getvalue() == f"{start}nobody knows\nplain\n"
        first = json.loads(lines[0])
        assert (first["priority"], first["message"]) == ("crit", "nobody knows")
