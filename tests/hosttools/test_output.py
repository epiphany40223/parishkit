"""Messages, the install log, untrusted values and the scrubbing of a
product's secrets."""

import errno
import functools
import io
import json
import re
import secrets
import sys

import pytest

from parishkit.hosttools import output
from parishkit.hosttools.layout import Secrets

from .neutral import EXAMPLE, SECRETS, secret, within_a_word

NOON = 1_796_385_600  # 2026-12-04T12:00:00Z
# The log as messages name it, as a product's layout gives it: one that
# is not Sync's (``neutral``), whose tools' words are their own.
LOG_NAME = EXAMPLE.log_name
# An output over the example product's secrets (``neutral.SECRETS``), as
# its layout gives them: no real product's shape. Each product's own
# tests hold its tools' outputs to its own patterns.
Output = functools.partial(output.Output, secrets=SECRETS)
Events = functools.partial(output.Events, secrets=SECRETS)
# What the example product's messages say in place of a secret.
REMOVED = SECRETS.removed


def test_untrusted_values_are_shown_plain():
    assert output.shown("plain value") == "plain value"
    assert output.shown("a\nfake line") == "a\\x0afake line"
    assert output.shown("\x1b[2Jcleared") == "\\x1b[2Jcleared"
    assert output.shown("abc\u202edcba") == "abc\\u202edcba"
    assert output.shown("back\\slash") == "back\\\\slash"
    assert output.shown("\U000e0041tag") == "\\U000e0041tag"


def test_a_long_value_is_cut_saying_how_long_it_was():
    assert output.shown("x" * 4, limit=4) == "xxxx"
    assert output.shown("ab cd", limit=3) == "ab ... (5 characters)"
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


def test_a_cut_never_splits_a_word():
    # A word is letters, digits, "_" and "-", which a product's secret
    # patterns match within (``layout.Secrets``): the word the cut would
    # split is left out whole, however long.
    assert output.shown("ab cdef", limit=4) == "ab ... (7 characters)"
    assert output.shown("ab-c_d9é", limit=4) == "... (8 characters)"
    assert output.shown("x" * 10, limit=4) == "... (10 characters)"
    # A cut between words keeps them both.
    assert output.shown("ab/cd", limit=3) == "ab/... (5 characters)"


def test_the_shared_output_knows_no_products_secrets():
    # Nothing is scrubbed by its shape alone: neither Sync's setup codes
    # nor Stewardship's tokens (43 URL-safe characters) are the example
    # product's secrets, so its output leaves them be.
    token = secrets.token_urlsafe(32)
    assert output.shown(token) == token
    assert output.Scrubber(SECRETS)(f"a {token}.") == f"a {token}."


def test_what_the_products_patterns_match_is_scrubbed():
    code = secret()
    scrub = output.Scrubber(SECRETS)
    text = f"enter this one-time setup code:\n\n    {code}\n\nIt works once."
    assert code not in scrub(text)
    # In the product's own words: no product's are the shared module's.
    assert scrub(text).count(REMOVED) == 1
    assert "setup code removed" not in scrub(text)
    # What the pattern does not match is left as it is.
    assert scrub(f"x{code}") == f"x{code}"
    assert scrub(code[:-1]) == code[:-1]


def test_a_code_it_saw_is_scrubbed_whatever_its_shape():
    scrub = output.Scrubber(SECRETS)
    scrub.saw("short-code")
    scrub.saw("")  # ignored: an empty code would match everywhere
    assert scrub("the code short-code, again short-code") == (
        f"the code {REMOVED}, again {REMOVED}"
    )


def test_the_example_products_pattern_keeps_within_a_word():
    # HT-R-030: a pattern that could match past a word would find no
    # secret beside an escape shown wrote (each product's own tests
    # check its pattern the same way).
    assert within_a_word(SECRETS.pattern)
    for keeps in (r"[\w-]{20}", r"(?:ab|c_d)+", r"[A-Z0-9_-]+(?=x)", r"\bA"):
        assert within_a_word(re.compile(keeps)), keeps
    for leaves in (r"Bearer\s[\w-]{20}", r"a.b", r"[^ ]{43}", r"a b", r"[!-~]+"):
        assert not within_a_word(re.compile(leaves)), leaves
    # Such a pattern would let a secret through: shown escapes the break.
    bearer = Secrets(re.compile(r"Bearer\s[\w-]{20}"), "[removed]")
    token = "Q" * 20
    assert token in output.Scrubber(bearer)(output.shown(f"Bearer\n{token}"))


def test_an_output_must_be_given_its_products_secrets():
    # No default: a tool that left them out would write unscrubbed.
    with pytest.raises(TypeError, match="secrets"):
        output.Output(lambda: NOON)
    with pytest.raises(TypeError, match="secrets"):
        output.Events(lambda: NOON, None, {})


class Log:
    """The install log, as a list of the lines written to it."""

    def __init__(self):
        self.lines = []

    def __call__(self, line):
        self.lines.append(line)


def test_a_message_is_scrubbed_on_the_terminal_and_in_the_log():
    code = secret()
    terminal, log = io.StringIO(), Log()
    out = Output(lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME)
    out.say(f"Setup code:\n    {code}")
    assert terminal.getvalue() == f"Setup code:\n    {REMOVED}\n"
    assert log.lines == [
        "2026-12-04T12:00:00Z Setup code:\n",
        f"2026-12-04T12:00:00Z     {REMOVED}\n",
    ]


def test_a_message_on_standard_error_is_scrubbed():
    code = secret()
    errors = io.StringIO()
    out = Output(lambda: NOON, errors=errors, log_name=LOG_NAME)
    out.error(f"refused: {code}")
    out.repeat([(f"lost {code}", OSError(f"full {code}"))])
    out.unclosed(OSError(code))
    assert code not in errors.getvalue()
    assert errors.getvalue().count(REMOVED) == 4


def test_a_message_recorded_reaches_the_log_alone_scrubbed():
    code = secret()
    terminal, log = io.StringIO(), Log()
    out = Output(lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME)
    out.record(f"Asked: the code {code}?")
    assert terminal.getvalue() == ""
    assert log.lines == [f"2026-12-04T12:00:00Z Asked: the code {REMOVED}?\n"]
    # Without a log it goes nowhere.
    Output(lambda: NOON, terminal=terminal).record("lost")
    assert terminal.getvalue() == ""


def test_without_a_log_messages_reach_the_terminal_only():
    terminal = io.StringIO()
    Output(lambda: NOON, terminal=terminal).say("hello")
    assert terminal.getvalue() == "hello\n"


def test_the_terminal_is_standard_output_by_default(capsys):
    Output(lambda: NOON).say("to stdout")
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
    out = Output(lambda: NOON, log=log, terminal=gone, log_name=LOG_NAME)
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
    Output(lambda: NOON).say("lost")
    assert sys.stdout is None


def test_a_closed_terminal_has_gone_too():
    gone = Gone(ValueError("I/O operation on closed file"), closed=True)
    out = Output(lambda: NOON, log=Log(), terminal=gone, log_name=LOG_NAME)
    out.say("one")
    out.say("two")
    assert gone.writes == 1


@pytest.mark.parametrize(
    "error", [BlockingIOError(errno.EAGAIN, "EAGAIN"), ValueError("not closed")]
)
def test_another_failure_loses_one_message_and_keeps_the_terminal(error):
    # Only a reader that has gone is let go; other failures may pass.
    log, failing = Log(), Gone(error)
    out = Output(lambda: NOON, log=log, terminal=failing, log_name=LOG_NAME)
    out.say("one")
    out.say("two")
    assert failing.writes == 2
    assert len(log.lines) == 2


def test_a_character_the_terminal_cannot_encode_is_written_escaped():
    # As on a host whose locale is not UTF-8: the message still arrives.
    raw = io.BytesIO()
    terminal = io.TextIOWrapper(raw, encoding="latin-1", write_through=True)
    out = Output(lambda: NOON, terminal=terminal)
    out.say("caf\u00e9 \u2713")
    out.say("next")
    # Escaped as a whole, in ASCII.
    assert raw.getvalue() == b"caf\\xe9 \\u2713\nnext\n"


@pytest.mark.parametrize("before", ["\n", "\x00", "\u202e", "\U000e0041", "\\"])
def test_an_escaped_value_cannot_hide_a_secret(before):
    # Escaping the character before a secret (a newline becomes \x0a, whose
    # last characters a secret may have) would join it to the secret; the
    # scrubbing reads each escape as the break the character was.
    code = secret()
    terminal, log = io.StringIO(), Log()
    out = Output(lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME)
    out.say("got " + output.shown(f"line{before}{code}{before}"))
    assert code not in terminal.getvalue()
    assert all(code not in line for line in log.lines)


# Secrets of any 24 word characters: unlike the example product's, one
# may start with what ends an escape (``x0a``).
LOOSE = Secrets(re.compile(r"(?<![\w-])[\w-]{24}(?![\w-])"), "[loose removed]")
LIKE_AN_ESCAPE = "x0a" + "Q" * 21


@pytest.mark.parametrize("before", ["\\", "\x01", "\n"])
def test_a_secret_that_starts_like_an_escape_is_found_after_one(before):
    # shown writes a backslash as \\ and \x01 as \x01: the secret after
    # either, though it starts with "x0a", is not read as part of an
    # escape, which would leave too little of it to match.
    terminal, log = io.StringIO(), Log()
    out = output.Output(
        lambda: NOON, log=log, terminal=terminal, log_name=LOG_NAME, secrets=LOOSE
    )
    out.say("it said " + output.shown(before + LIKE_AN_ESCAPE) + ".")
    assert "Q" * 21 not in terminal.getvalue() + "".join(log.lines)
    assert terminal.getvalue().endswith(f"{LOOSE.removed}.\n")


def test_a_lone_backslash_before_a_secret_cannot_hide_it():
    # Text not written by shown (an error's own words) may have one
    # backslash right before a secret that starts like an escape's tail:
    # the whole text is scrubbed too, not only the pieces between what
    # look like escapes (review of #3538).
    said = output.Scrubber(LOOSE)(f"it failed (\\{LIKE_AN_ESCAPE}).")
    assert said == f"it failed (\\{LOOSE.removed})."


def test_a_cut_through_a_secret_cannot_leave_part_of_it():
    # Spaces are no word characters: the secret stands on its own, and
    # the cut at 200 would otherwise leave its first ten characters.
    code = secret()
    assert code[:10] not in output.shown(" " * 190 + code)
    assert output.shown(" " * 190 + code) == " " * 190 + "... (218 characters)"
    # Nor its first seven, the cut falling on the "-" inside it.
    assert (" " * 193 + code)[200] == "-"
    assert output.shown(" " * 193 + code) == " " * 193 + "... (221 characters)"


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
    out = Output(lambda: NOON, log=log, log_name=LOG_NAME)
    out.say("check \u2713")
    assert sys.stdout is None
    out.say("still logged")
    assert [line.split(" ", 1)[1] for line in log.lines] == [
        "check \u2713\n",
        "still logged\n",
    ]


def test_a_cut_value_says_how_long_the_original_was():
    code = secret()
    assert output.shown(code + " " * 300, limit=10).endswith("(328 characters)")


# A program's output, and the messages the log failed to take.


def test_a_programs_output_reaches_the_terminal_as_it_is_and_never_the_log():
    log, terminal = Log(), io.StringIO()
    out = Output(lambda: NOON, log, terminal=terminal, log_name=LOG_NAME)
    code = secret()
    out.relay(f"code: {code}\nno newline".encode() + b"\xff")
    assert terminal.getvalue() == f"code: {code}\nno newline�"
    assert log.lines == []


def test_an_output_given_a_log_must_be_given_its_name():
    # The name is the product's (its Layout's log_name): no default.
    with pytest.raises(ValueError, match="given its name"):
        Output(lambda: NOON, log=Log())


def test_an_output_given_no_logs_name_cannot_say_what_a_log_lost():
    # It would have no name to give it; nothing is written.
    errors = io.StringIO()
    out = Output(lambda: NOON, terminal=io.StringIO(), errors=errors)
    out.repeat([])  # nothing lost: nothing to say
    with pytest.raises(ValueError, match="no log's name"):
        out.repeat([("first", OSError("one"))])
    with pytest.raises(ValueError, match="no log's name"):
        out.unclosed(OSError("one"))
    assert errors.getvalue() == ""


def test_the_messages_the_log_failed_to_take_are_said_again_on_standard_error():
    errors = io.StringIO()
    out = Output(lambda: NOON, terminal=io.StringIO(), errors=errors, log_name=LOG_NAME)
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
    out = Output(lambda: NOON, errors=errors, log_name=LOG_NAME)
    out.repeat([("café", OSError("full"))])
    assert raw.getvalue().splitlines()[0] == b"caf\\xe9"
    errors.close()
    out.repeat([("after", OSError("full"))])  # closed: nothing raised


def test_the_updaters_events_are_json_lines_scrubbed_with_their_fields():
    # HT-R-030: one JSON line per event, the terminal (the journal) given
    # the plain message, scrubbed as the log is.
    lines, terminal = [], io.StringIO()
    code = secret()
    fields = {"product": "example", "run": "r1"}
    out = Events(lambda: NOON, lines.append, fields, terminal, None, LOG_NAME)
    out.say(f"code {code}", "end", step="change", outcome="failed")
    out.record("only logged", limit=5)
    out.fields["to"] = "example-v2"
    out.say("plain")
    assert terminal.getvalue() == f"code {REMOVED}\nplain\n"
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
        "message": f"code {REMOVED}",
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
        out = Events(lambda: NOON, lines.append, {}, terminal, None, LOG_NAME, journal)
        out.say("nobody knows", "notify", priority=output.CRIT)
        out.say("plain")
        assert terminal.getvalue() == f"{start}nobody knows\nplain\n"
        first = json.loads(lines[0])
        assert (first["priority"], first["message"]) == ("crit", "nobody knows")
