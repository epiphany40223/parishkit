"""What a step's process tells its supervisor (jobs spec, Progress protocol).

One JSON object a line, in UTF-8, on a pipe of its own. Each event is a
dataclass here, and both ends build it: what the step sends is checked where
it is sent, and what arrives is checked again, since a broken or hostile
step can write anything.

Names of people go only into a ``change``. Everything else stays with the
run's history, and a reason is copied to other steps, the log and alerts.

Nothing here reads or writes a file or a pipe. The supervisor gives a
``Reader`` the bytes that are there, so reading can never block it.
"""

import dataclasses
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from parishkit.sync.logbook.writer import storable

# The longest line, its newline not counted.
MAX_LINE = 64 * 1024
# How deep a log event's fields may nest.
MAX_DEPTH = 20
# The largest number: what a JSON number holds exactly everywhere.
MAX_NUMBER = 2**53
# The longest text of each field, in characters. Longer text is cut, so a
# long message never costs its event.
TEXT = {
    "phase": 100,
    "unit": 40,
    "message": 500,
    "msg": 8000,
    "what": 300,
    "whom": 500,
    "why": 500,
    "summary": 2000,
    "reason": 2000,
    "where": 2000,
}
SUCCEEDED, FAILED = "succeeded", "failed"
# How many of these one step may send. More are dropped and counted.
MOST_LOGS = 10_000
MOST_CHANGES = 5_000
# The most its log events may take together, in bytes: 10,000 of the longest
# would be 640 MB in the log table. A step may print as much.
MOST_LOG_BYTES = 4 * 1024 * 1024
# How many bad lines are described. More are only counted.
MOST_PROBLEMS = 20
# What stands for a log event's fields that can't be sent.
NO_FIELDS = {"left_out": "The fields were too large or nested too deeply."}


class Malformed(ValueError):
    """An event that breaks the rules. Its text never repeats a value."""


# ---- The fields --------------------------------------------------------------


def text(name: str, value: Any) -> str:
    """Text that can be stored and shown, cut to the field's limit."""
    if not isinstance(value, str):
        raise Malformed(f"{name} must be text")
    value = storable(value)
    limit = TEXT[name]
    return value if len(value) <= limit else value[: limit - 1] + "…"


def whole(name: str, value: Any) -> int:
    """A count."""
    if type(value) is not int or not 0 <= value <= MAX_NUMBER:
        raise Malformed(f"{name} must be a whole number, 0 or more")
    return value


def check(name: str, value: Any) -> Any:
    """One field's value, as the event keeps it. A name means the same in
    every event that has it."""
    if name in TEXT:
        return text(name, value)
    if name == "total" and value is None:
        return None
    if name == "status":
        if value not in (SUCCEEDED, FAILED):
            raise Malformed("status must be succeeded or failed")
        return value
    if name in ("crashed", "loses"):
        if type(value) is not bool:
            raise Malformed(f"{name} must be true or false")
        return value
    if name == "fields":
        if not isinstance(value, dict) or too_deep(value):
            raise Malformed("fields must be an object, not nested too deeply")
        return storable(value)
    number = whole(name, value)
    if name == "level" and not 1 <= number <= 50:
        raise Malformed("level must be from 1 to 50")
    return number


def too_deep(value: Any) -> bool:
    """Whether a value nests deeper than ``MAX_DEPTH``. Level by level, so
    that no depth can exhaust the stack."""
    layer = [value]
    for _ in range(MAX_DEPTH + 1):
        layer = [
            item
            for holder in layer
            if isinstance(holder, dict | list | tuple)
            for item in (holder.values() if isinstance(holder, dict) else holder)
        ]
        if not layer:
            return False
    return True


# ---- The events --------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One event. Building one checks it, or raises ``Malformed``."""

    def __post_init__(self):
        """Check every field (``check``)."""
        for name, value in self.values().items():
            object.__setattr__(self, name, check(name, value))

    def values(self) -> dict[str, Any]:
        """The fields by name."""
        return {
            field.name: getattr(self, field.name) for field in dataclasses.fields(self)
        }


@dataclass(frozen=True)
class Progress(Event):
    """How far a phase is. ``total`` is None when nobody knows it, and
    ``done`` can pass it, as a total may be a guess."""

    phase: str
    done: int
    total: int | None
    unit: str
    message: str


@dataclass(frozen=True)
class Log(Event):
    """One log record. ``level`` is logging's number."""

    level: int
    msg: str
    fields: dict


@dataclass(frozen=True)
class Counts(Event):
    """What the step has done so far: each replaces the last."""

    added: int
    removed: int
    updated: int
    unchanged: int
    errors: int


@dataclass(frozen=True)
class Heartbeat(Event):
    """The step's code got something done."""


@dataclass(frozen=True)
class Change(Event):
    """One thing a Preview would do: what, to whom, and why. The only event
    that may name a person. ``loses`` is whether it removes or overwrites
    something."""

    what: str
    whom: str
    why: str
    loses: bool = False


@dataclass(frozen=True)
class Result(Event):
    """How the step ended: the last event, sent once.

    ``where`` says where in Sync's code an unexpected exception came from, for
    the log. It is here and not in a log event, as those can be dropped.
    ``crashed`` tells such a failure from one that the job reported itself.
    """

    status: str
    summary: str
    reason: str
    where: str = ""
    crashed: bool = False


EVENTS: dict[str, type[Event]] = {
    "progress": Progress,
    "log": Log,
    "counts": Counts,
    "heartbeat": Heartbeat,
    "change": Change,
    "result": Result,
}
KINDS = {kind: name for name, kind in EVENTS.items()}


# ---- Lines -------------------------------------------------------------------


def encode(event: Event) -> bytes:
    """An event's line, newline included, never longer than a reader takes.
    Only a log event's fields can make it too long, and they are left out."""
    line = json.dumps(
        {"event": KINDS[type(event)], **event.values()},
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(line) > MAX_LINE and isinstance(event, Log):
        return encode(dataclasses.replace(event, fields=NO_FIELDS))
    return line + b"\n"


def refuse(word: str) -> None:
    """NaN and the infinities, which Python's JSON would read."""
    raise Malformed("it holds a number that isn't finite")


def finite(digits: str) -> float:
    """A JSON number with a fraction or an exponent; 1e999 is infinite."""
    number = float(digits)
    if not math.isfinite(number):
        refuse(digits)
    return number


def decode(line: bytes) -> Event:
    """The event of one line, or ``Malformed``, saying why without quoting
    the line: it could hold anything."""
    try:
        # Decoded first: json would also take UTF-16 and UTF-32.
        found = json.loads(
            line.decode("utf-8"), parse_constant=refuse, parse_float=finite
        )
    except Malformed:
        raise
    except UnicodeDecodeError:
        raise Malformed("it isn't UTF-8") from None
    except (ValueError, RecursionError):
        raise Malformed("it isn't JSON that Sync can read") from None
    name = found.pop("event", None) if isinstance(found, dict) else None
    if not isinstance(name, str) or name not in EVENTS:
        raise Malformed("it isn't an event that Sync knows")
    try:
        return EVENTS[name](**found)
    except TypeError:
        raise Malformed(f"a {name} event has the wrong fields") from None


class Reader:
    """Turns what comes through the pipe into events, whatever it is.

    ``feed`` takes the bytes that are there, and ``close`` is called when no
    more will come. Memory stays bounded: one line at most is kept, and logs
    and changes past their limits are dropped. A change that loses something is
    still taken in place of one that doesn't (``displaced``).

    ``problem`` is told of each bad line in words that never quote it, up to
    ``MOST_PROBLEMS``; ``close`` tells of the rest as one number.

    ``result`` is the step's first result. Whatever follows it is skipped, a
    second result included: the first can't be taken back.
    """

    def __init__(self, problem: Callable[[str], None]):
        self.result: Result | None = None
        self._tell = problem
        self._problems = 0
        self._line = bytearray()
        # The line being read is too long: skip to its end.
        self._skipping = False
        self._left = {Log: MOST_LOGS, Change: MOST_CHANGES}
        self._log_bytes = MOST_LOG_BYTES
        # How many of each were dropped, as a dropped one shows life too.
        self.dropped = {Log: 0, Change: 0}
        # The changes given out that lose nothing, and how many of those have
        # since made room for one that does: they count as dropped.
        self._harmless = self.displaced = 0

    def feed(self, data: bytes) -> list[Event]:
        """The events that ``data`` completes, in order."""
        events = []
        first, *others = data.split(b"\n")
        self._extend(first)
        for piece in others:
            # A newline came before this piece. An empty line is how a step
            # ends one it was interrupted in (``worker.Pipe``).
            if self._line and (event := self._take(bytes(self._line))) is not None:
                events.append(event)
            self._line.clear()
            self._skipping = False
            self._extend(piece)
        return events

    def close(self) -> None:
        """Report a last line that was cut, and what was only counted."""
        if self._line:
            self._problem("it was cut short")
            self._line.clear()
        if self._problems > MOST_PROBLEMS:
            more = self._problems - MOST_PROBLEMS
            self._tell(f"Skipped {more} more lines from the job that Sync can't read.")
        for kind, count in self.dropped.items():
            if count:
                self._tell(
                    f"Dropped {count} {KINDS[kind]} events: the job sent too many."
                )

    def _extend(self, piece: bytes) -> None:
        """Add to the line being read, unless it is too long."""
        if self._skipping:
            return
        self._line += piece
        if len(self._line) > MAX_LINE:
            self._line.clear()
            self._skipping = True
            self._problem("it is too long")

    def _take(self, line: bytes) -> Event | None:
        """One line's event, or None when it is skipped or dropped."""
        try:
            event = decode(line)
        except Malformed as error:
            return self._problem(str(error))
        if self.result is not None:
            return self._problem("it came after the result")
        kind = type(event)
        if kind is Result:
            self.result = event
        elif kind in self._left:
            size = len(line) if kind is Log else 0
            loses = kind is Change and event.loses
            if not self._left[kind] or size > self._log_bytes:
                self.dropped[kind] += 1
                if not (loses and self._harmless):
                    return None
                self._harmless -= 1
                self.displaced += 1
                return event
            self._left[kind] -= 1
            self._log_bytes -= size
            self._harmless += kind is Change and not loses
        return event

    def _problem(self, why: str) -> None:
        """Count a skipped line, and describe the first few."""
        self._problems += 1
        if self._problems <= MOST_PROBLEMS:
            self._tell(f"Skipped a line from the job: {why}.")


def scrub(value: Any, secrets: Iterable[str]) -> Any:
    """A plain value with each of these texts replaced, wherever it stands,
    in their order: the longest first, as one may hold another. For use before
    an event is built, which could cut one in half."""
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
    elif isinstance(value, dict):
        return {scrub(k, secrets): scrub(item, secrets) for k, item in value.items()}
    elif isinstance(value, list | tuple):
        return [scrub(item, secrets) for item in value]
    return value
