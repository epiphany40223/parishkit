"""Messages to the terminal and the install log.

This is the only module that writes messages (a structural test holds the
others to that). The rules it keeps:

- every message is scrubbed of the product's secrets before it is
  written anywhere: the terminal (the journal, under the updater's
  unit), standard error and the log, which gets each with a UTC
  timestamp (R-OTH-3, HT-R-030). What a secret looks like, and what a
  message says in its place, is the product's own: its
  ``Layout.secrets``, which each ``Output`` is given (#3538);
- a value read from outside (a file, a program's output, ``release.json``)
  is shown through ``shown``: control and other unprintable characters
  escaped, and cut to a bounded length, never through a word, so the
  scrubbing still finds a secret in it whole;
- a terminal that has gone away (its reader closed) is not fatal: the log
  still gets the message, and the run goes on to its cleanup;
- a program's own output (a host command's Sync command) is passed to the
  terminal as it is (``relay``), never to the log: it may hold a setup
  code, which reaches the administrator this way alone (R-OTH-3);
- a message the log failed to take never stops the run: once cleanup has
  ended, the flow has ``repeat`` say it again on standard error, with a
  line saying the log is incomplete (PS-R-014); a log that cannot be
  closed is said there too (``unclosed``).

The shared updater's log takes the same messages as JSON lines, one per
event (``Events``, HT-R-030).

``runtime`` writes its own refusal, since it runs before this module may
be imported; it is the one exception.
"""

import datetime
import errno
import json
import re
import sys

# The longest untrusted value shown in full.
SHOWN_LIMIT = 200

# A product's secret patterns each match within one run of word
# characters: letters, digits, "_" and "-" (``layout.Secrets``).
# ``shown`` never cuts through such a run, so it never leaves part of a
# secret that the scrubbing could no longer find.
_WORD = re.compile(r"[\w-]")
_LAST_WORD = re.compile(r"[\w-]+\Z")
# What ``shown`` writes for a backslash or a character it escapes. The
# scrubbing reads each as the break between words the character was, so
# a secret beside one is still found whole: ``\x0a`` ends in characters
# a secret may have.
_ESCAPE = re.compile(r"(\\(?:\\|x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8}))")


def reason(error):
    """The system's words for an ``OSError`` (its ``strerror``); fixed
    ones for one raised without any. Never the error's own text, which
    may name anything and would otherwise print as "None"."""
    return error.strerror or "no reason given"


def error_words(error):
    """What an error says, bounded: an ``OSError`` in the system's words
    (``reason``), any other in its own, or its type's name."""
    if isinstance(error, OSError):
        return reason(error)
    return shown(str(error) or type(error).__name__)


def shown(value, limit=SHOWN_LIMIT):
    """Return an untrusted value as plain, bounded text for a message.

    Every unprintable character (controls, line breaks, bidirectional
    overrides and other format characters) is escaped, so a value can't
    move the cursor, fake a second line or reorder what is shown. A value
    longer than ``limit`` characters is cut there, before escaping (so no
    escape is split), saying how long it was; a word the cut would split
    is left out whole. It knows no product's secrets: the output that
    writes the message scrubs them (``Output``), and since a cut never
    splits a word and the scrubbing reads each escape as a break between
    words, it still finds a secret here whole.
    """
    text = str(value)
    kept = text[:limit]
    if len(text) > limit and _WORD.match(text, limit):
        kept = _LAST_WORD.sub("", kept)
    plain = "".join(
        char if char.isprintable() and char != "\\" else _escaped(char) for char in kept
    )
    if len(text) <= limit:
        return plain
    return f"{plain}... ({len(text)} characters)"


def _escaped(char):
    """Escape one character the way Python writes it in a string."""
    if char == "\\":
        return "\\\\"
    code = ord(char)
    if code <= 0xFF:
        return f"\\x{code:02x}"
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


def timestamp(now):
    """Format a time (seconds since the epoch) as UTC, to the second."""
    moment = datetime.datetime.fromtimestamp(int(now), datetime.UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(now):
    """Format a time (seconds since the epoch) as a backup's name has it:
    UTC, to the second, with no colon (``20231114T221320Z``)."""
    moment = datetime.datetime.fromtimestamp(int(now), datetime.UTC)
    return moment.strftime("%Y%m%dT%H%M%SZ")


class Scrubber:
    """Remove a product's secrets from text bound for the terminal, the
    log or CI logs.

    ``secrets`` is the product's (its ``Layout.secrets``, a
    ``layout.Secrets``). It replaces, with the product's own words for
    a secret removed, every code it was told about (``saw``), whatever
    its shape, and anything the product's pattern matches, both in the
    whole text and between the escapes ``shown`` writes.
    """

    def __init__(self, secrets):
        self._secrets = secrets
        self._seen = set()

    def saw(self, code):
        """Remember a code to scrub from now on."""
        if code:
            self._seen.add(code)

    def __call__(self, text):
        """Return ``text`` with every secret replaced."""
        pattern, removed = self._secrets.pattern, self._secrets.removed
        # Longest first, so a code that contains another is replaced whole.
        for code in sorted(self._seen, key=len, reverse=True):
            text = text.replace(code, removed)
        # The whole text first: text not written by ``shown`` may have a
        # lone backslash right before a secret, which the split below
        # would take, with the secret's first characters, for an escape.
        text = pattern.sub(removed, text)
        # Then the pieces between escapes, which split keeps at the odd
        # places, so an escape right before a secret cannot hide it.
        pieces = _ESCAPE.split(text)
        pieces[::2] = [pattern.sub(removed, piece) for piece in pieces[::2]]
        return "".join(pieces)


class Output:
    """Write messages, scrubbed, to the terminal and the install log.

    ``secrets`` is what the product's secrets look like (its
    ``Layout.secrets``), which every message is scrubbed of wherever it
    goes (``scrub``); only ``relay`` writes anything as it is. There is
    no default: an output given none is refused (``TypeError``), so no
    product's tools write unscrubbed. ``clock`` returns the time in
    seconds since the epoch (the host's clock, so tests can fix it); it
    is read only for the log. ``log`` takes one finished line at a time;
    until the log is open (and in tools without one) it is None.
    ``terminal`` is a text stream, standard output unless a test gives
    another (a lock holder gives the tool's standard error); ``errors``
    is where ``repeat`` writes, standard error unless a test gives
    another. ``log_name`` is the log as ``repeat`` and ``unclosed`` name
    it, its label and path (the tool's ``Layout.log_name``, such as
    "install log /var/log/..."): an output given a log must be given its
    name, and one given no name cannot say that a log lost lines
    (``ValueError``).
    """

    def __init__(
        self, clock, log=None, terminal=None, errors=None, log_name=None, *, secrets
    ):
        if log is not None and log_name is None:
            raise ValueError("an output given a log must be given its name")
        self._clock = clock
        self._log = log
        self._log_name = log_name
        self._terminal = sys.stdout if terminal is None else terminal
        self._errors = sys.stderr if errors is None else errors
        self.scrub = Scrubber(secrets)

    def say(self, text):
        """Write a message, scrubbed, to the terminal and the log."""
        if self._terminal is not None:
            self._write(self.scrub(text) + "\n")
        self.record(text)

    def use_log(self, log):
        """Write the log's lines to ``log`` from now on: a rotated log's
        new file (``durable.Durable.rotate_log``), under the same name."""
        self._log = log

    def record(self, text):
        """Write a message to the install log alone, scrubbed: what the
        terminal was shown some other way (a question, which the host
        writes to the terminal it reads the answer from)."""
        if self._log is not None:
            stamp = timestamp(self._clock())
            for line in self.scrub(text).splitlines() or [""]:
                self._log(f"{stamp} {line}\n")

    def relay(self, data):
        """Pass a program's output (bytes) to the terminal as it is,
        unscrubbed, never to the log: it may hold a setup code, which
        reaches the terminal only (R-OTH-3)."""
        if self._terminal is not None:
            self._write(data.decode("utf-8", "replace"))

    def repeat(self, failures):
        """Say again on standard error the messages the log failed to
        take, each ``(text, error)``, and that the log is incomplete
        (PS-R-014). The flow calls this once its cleanup has ended; it
        changes nothing else, the exit status included. A standard error
        that cannot be written is let go: nothing more can be said."""
        if not failures:
            return
        self._named()
        for text, _ in failures:
            self._error(text)
        self._error(
            f"The {self._log_name} is incomplete: the "
            f"{'message' if len(failures) == 1 else f'{len(failures)} messages'} "
            f"above could not be written to it ({failures[-1][1]})."
        )

    def unclosed(self, error):
        """Say on standard error that closing the log failed, so
        lines written to it may be lost (PS-R-014); the flow calls this
        last, and it changes nothing else, the exit status included."""
        self._named()
        self._error(
            f"The {self._log_name} may be incomplete: it could not be closed ({error})."
        )

    def error(self, text):
        """Say a message on standard error only: a refusal made before
        anything else may be written (a holder mode's, ``command.hold``)."""
        self._error(text)

    def _named(self):
        """Refuse (``ValueError``) to say what a log lost from an output
        given no log's name, which would have none to give it."""
        if self._log_name is None:
            raise ValueError("an output given no log's name cannot name one")

    def _error(self, text):
        """Write one line to standard error, scrubbed, as well as it can."""
        try:
            self._errors.write(self.scrub(text) + "\n")
            self._errors.flush()
        except UnicodeEncodeError:
            self._error(text.encode("ascii", "backslashreplace").decode("ascii"))
        except (OSError, ValueError):
            pass  # a reader that has gone: there is nowhere else to say it

    def _write(self, text):
        """Write text to the terminal, as well as it can.

        A character the terminal's encoding lacks is written escaped. A
        reader that has gone (a broken pipe, a hung-up terminal, a closed
        stream) is let go for the rest of the run; any other failure loses
        this text on the terminal only.
        """
        try:
            self._terminal.write(text)
            self._terminal.flush()
        except UnicodeEncodeError:
            # ASCII always encodes, so this cannot come back here; a reader
            # that has gone meanwhile is handled as below.
            self._write(text.encode("ascii", "backslashreplace").decode("ascii"))
        except (BrokenPipeError, ConnectionResetError):
            self._gone()
        except OSError as error:
            if error.errno in (errno.EIO, errno.ENXIO):
                self._gone()
        except ValueError:
            try:
                closed = self._terminal.closed
            except AttributeError:  # a stream without the attribute
                closed = False
            if closed:
                self._gone()

    def _gone(self):
        """Stop writing to a terminal whose reader has gone.

        The run carries on to its cleanup and the log still gets every
        message. Standard output is dropped too, so Python does not flush
        it again at exit, fail, and turn the tool's exit status into 120.
        """
        if self._terminal is sys.stdout:
            sys.stdout = None
        self._terminal = None


# The keys every event of the update log has, in this order, each null
# when unknown (HT-R-030); an event's own details follow, the message last,
# so a person reading the file sees it at the end of the line.
EVENT_KEYS = ("time", "product", "run", "event", "step", "outcome", "from", "to")
# An event's ``priority`` when nobody may know of a trouble (HT-R-026), and
# what systemd reads at the start of a line as the journal's priority of
# that name (sd-daemon(3)), taking it off.
CRIT = "crit"
JOURNAL_CRIT = "<2>"


class Events(Output):
    """An output whose log takes one JSON line per event (HT-R-030): the
    ``EVENT_KEYS`` (the UTC time, ``fields``: the product's machine name,
    the run ID and, once known, the releases from and to; the event, its
    step and outcome), any details of its own, and the plain message,
    scrubbed as every log line is.

    ``say`` writes the message to the terminal (the journal, under the
    updater's unit), scrubbed, and the event to the log; ``record`` the
    event to the log alone. A plain message is the event ``message``. One
    whose ``priority`` is ``CRIT`` goes to the journal at that priority
    (HT-R-026), where the terminal is the journal (``journal``).
    """

    def __init__(
        self,
        clock,
        log,
        fields,
        terminal=None,
        errors=None,
        log_name=None,
        journal=False,
        *,
        secrets,
    ):
        super().__init__(clock, log, terminal, errors, log_name, secrets=secrets)
        self.fields, self.journal = dict(fields), journal

    def say(self, text, event="message", **details):
        """Write a message to the terminal and its event to the log."""
        if self._terminal is not None:
            crit = self.journal and details.get("priority") == CRIT
            # The journal's priority prefix is ours, not the message's: it
            # goes outside the scrubbing.
            self._write((JOURNAL_CRIT if crit else "") + self.scrub(text) + "\n")
        self.record(text, event, **details)

    def record(self, text, event="message", **details):
        """Write an event, with its message, to the log alone."""
        if self._log is not None:
            line = dict.fromkeys(EVENT_KEYS)
            line |= {"time": timestamp(self._clock()), **self.fields, **details}
            line |= {"event": event, "message": self.scrub(text)}
            self._log(json.dumps(line, ensure_ascii=True) + "\n")
