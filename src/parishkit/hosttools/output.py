"""Messages to the terminal and the install log.

This is the only module that writes messages (a structural test holds the
others to that). The rules it keeps:

- the install log gets every message with a UTC timestamp, and never a
  setup code: everything written to it is scrubbed first (R-OTH-3). The
  terminal gets messages as they are, so a setup code a host command
  prints still reaches the administrator;
- a value read from outside (a file, a program's output, ``release.json``)
  is shown through ``shown``: control and other unprintable characters
  escaped, and cut to a bounded length;
- a terminal that has gone away (its reader closed) is not fatal: the log
  still gets the message, and the run goes on to its cleanup;
- a program's own output (a host command's Sync command) is passed to the
  terminal as it is (``relay``), never to the log: it may hold a setup
  code (R-OTH-3);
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

# A setup code is ``secrets.token_urlsafe(32)`` (parishkit.sync.setup's
# TOKEN_BYTES): 43 characters of the URL-safe base64 alphabet. Anything of
# that shape standing on its own is scrubbed, whether or not this run saw
# it printed; a test ties the shape to the real tokens.
# A one-off container's name (``oneoff.NAME``'s pattern, which a test
# holds this to) is never taken for one: with a seven-digit process ID it
# is 43 such characters too, and a refusal that names a leftover one-off
# and its removal must name it whole, on the terminal and in the log
# (R-LCK-12, R-PROC-10). It is no secret, and no setup code has its shape.
ONE_OFF = r"parishkit-sync-run-[1-9][0-9]*-[0-9a-f]{16}"
_EDGE = r"(?![A-Za-z0-9_-])"
SETUP_CODE = re.compile(
    rf"(?<![A-Za-z0-9_-])(?!{ONE_OFF}{_EDGE})[A-Za-z0-9_-]{{43}}{_EDGE}"
)
SCRUBBED = "[setup code removed]"


def reason(error):
    """The system's words for an ``OSError`` (its ``strerror``); fixed
    ones for one raised without any. Never the error's own text, which
    may name anything and would otherwise print as "None"."""
    return error.strerror or "no reason given"


def shown(value, limit=SHOWN_LIMIT):
    """Return an untrusted value as plain, bounded text for a message.

    Every unprintable character (controls, line breaks, bidirectional
    overrides and other format characters) is escaped, so a value can't
    move the cursor, fake a second line or reorder what is shown. A value
    longer than ``limit`` characters is cut there, before escaping (so no
    escape is split), saying how long it was. Anything shaped like a
    setup code is removed first: escaping a character before it, or a
    cut through it, would hide it from the log's scrubbing. So a flow
    meant to show the administrator a setup code must not pass it through
    here, or the terminal gets "[setup code removed]".
    """
    original = str(value)
    text = SETUP_CODE.sub(SCRUBBED, original)
    plain = "".join(
        char if char.isprintable() and char != "\\" else _escaped(char)
        for char in text[:limit]
    )
    if len(text) <= limit:
        return plain
    return f"{plain}... ({len(original)} characters)"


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
    """Remove setup codes from text bound for the install log or CI logs.

    It removes every code it was told about (``saw``), whatever its shape,
    and anything shaped like a setup code.
    """

    def __init__(self):
        self._seen = set()

    def saw(self, code):
        """Remember a code to scrub from now on."""
        if code:
            self._seen.add(code)

    def __call__(self, text):
        """Return ``text`` with every setup code replaced."""
        # Longest first, so a code that contains another goes whole.
        for code in sorted(self._seen, key=len, reverse=True):
            text = text.replace(code, SCRUBBED)
        return SETUP_CODE.sub(SCRUBBED, text)


class Output:
    """Write messages to the terminal and, scrubbed, to the install log.

    ``clock`` returns the time in seconds since the epoch (the host's
    clock, so tests can fix it); it is read only for the log. ``log``
    takes one finished line at a time; until the log is open (and in tools
    without one) it is None. ``terminal`` is a text stream, standard
    output unless a test gives another (a lock holder gives the tool's
    standard error); ``errors`` is where ``repeat`` writes, standard error
    unless a test gives another. ``log_name`` is the log as ``repeat``
    and ``unclosed`` name it, its label and path (the tool's
    ``Layout.log_name``, such as "install log /var/log/..."): an output
    given a log must be given its name, and one given no name cannot say
    that a log lost lines (``ValueError``).
    """

    def __init__(self, clock, log=None, terminal=None, errors=None, log_name=None):
        if log is not None and log_name is None:
            raise ValueError("an output given a log must be given its name")
        self._clock = clock
        self._log = log
        self._log_name = log_name
        self._terminal = sys.stdout if terminal is None else terminal
        self._errors = sys.stderr if errors is None else errors
        self.scrub = Scrubber()

    def say(self, text):
        """Write a message: as it is to the terminal, scrubbed to the log."""
        if self._terminal is not None:
            self._write(text + "\n")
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
        """Pass a program's output (bytes) to the terminal as it is, never
        to the log: it may hold a setup code, which reaches the terminal
        only (R-OTH-3)."""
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
        """Write one line to standard error, as well as it can."""
        try:
            self._errors.write(text + "\n")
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
    updater's unit) as it is, and the event to the log; ``record`` the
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
    ):
        super().__init__(clock, log, terminal, errors, log_name)
        self.fields, self.journal = dict(fields), journal

    def say(self, text, event="message", **details):
        """Write a message to the terminal and its event to the log."""
        if self._terminal is not None:
            crit = self.journal and details.get("priority") == CRIT
            self._write((JOURNAL_CRIT if crit else "") + text + "\n")
        self.record(text, event, **details)

    def record(self, text, event="message", **details):
        """Write an event, with its message, to the log alone."""
        if self._log is not None:
            line = dict.fromkeys(EVENT_KEYS)
            line |= {"time": timestamp(self._clock()), **self.fields, **details}
            line |= {"event": event, "message": self.scrub(text)}
            self._log(json.dumps(line, ensure_ascii=True) + "\n")
