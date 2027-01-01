"""What the host's updater did, as audit records (``parishkit-sync host-event``).

The updater runs on the host, outside the image, and may be newer than this
release: after a rollback to it, this release records the update that
failed. So the event's form is a contract with every later updater
(deployment spec, The image's commands for the host):

- it is one JSON object of at most ``LARGEST`` bytes and ``MOST_FIELDS``
  fields, no name twice in it or in an object inside it;
- a ``format`` or an ``event`` this release does not know is ``Unknown``:
  nothing is recorded, and sending it again cannot help;
- a field it does not know, whatever its name and value, is left out, and
  the answer names it: the event
  is recorded all the same, since a record without a detail is better than
  none;
- anything else wrong is ``Malformed``.

An event is recorded once, by its ``event`` and ``id``, however often it is
sent: the updater sends it again when it never saw the answer.
"""

import json
import re
from datetime import datetime

from django.db import transaction

from parishkit.sync import audit
from parishkit.sync.audit.models import AuditRecord

FORMAT = 1
LARGEST = 16 * 1024
# Each event, and the outcome its record shows.
EVENTS = {
    "update.done": "ok",
    "update.failed": "failed",
    "update.rolled_back": "rolled_back",
}
# Counted whole, ``format`` and ``event`` included, known or not.
MOST_FIELDS = 32
MESSAGE_LENGTH = 2000
# The most the answer shows of a field's name that it leaves out.
NAME_LENGTH = 40
RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
TIME = "%Y-%m-%dT%H:%M:%SZ"


class Malformed(ValueError):
    """The event breaks the form; its text says how, never quoting it."""


class Unknown(ValueError):
    """An event of a kind or format that came after this release."""


def _object(pairs):
    """A JSON object, refused if it names a field twice."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise Malformed("a field is named twice")
    return found


def _constant(_name):
    """Refuse NaN and the infinities, which are not JSON."""
    raise Malformed("it is not JSON")


def line(text: str) -> str:
    """``text`` as one line of printable text."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def _matching(pattern):
    """A reader of text that ``pattern`` matches whole."""

    def read(value):
        if isinstance(value, str) and pattern.fullmatch(value):
            return value
        raise ValueError

    return read


def _time(value):
    """A UTC time, ``YYYY-MM-DDTHH:MM:SSZ``, in exactly that form."""
    if not isinstance(value, str):
        raise ValueError
    if datetime.strptime(value, TIME).strftime(TIME) != value:
        raise ValueError
    return value


def _flag(value):
    """True or false."""
    if isinstance(value, bool):
        return value
    raise ValueError


def _message(value):
    """One printable line, cut to ``MESSAGE_LENGTH``: words for a person, so
    a long one is shortened and never refused."""
    if not isinstance(value, str):
        raise ValueError
    text = line(value)
    return text if len(text) <= MESSAGE_LENGTH else text[: MESSAGE_LENGTH - 1] + "…"


# Each field's reader. The first three are needed; the rest may be left out.
NEEDED = ("id", "time", "to")
FIELDS = {
    "id": _matching(re.compile(r"[A-Za-z0-9._-]{1,64}")),
    "time": _time,
    "to": _matching(RELEASE),
    "from": _matching(RELEASE),
    "updater": _matching(RELEASE),
    "step": _matching(re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")),
    "message": _message,
    "held": _flag,
}


def parse(raw: bytes) -> tuple[str, dict, list[str]]:
    """The event in ``raw``: its name, its known fields and the names of
    those this release does not know."""
    if len(raw) > LARGEST:
        raise Malformed(f"it is over {LARGEST} bytes")
    try:
        found = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant
        )
    except Malformed:
        raise
    except (ValueError, RecursionError):
        raise Malformed("it is not JSON") from None
    if not isinstance(found, dict):
        raise Malformed("it is not a JSON object")
    # The format first: another one may change all that follows.
    fields, number = len(found), found.pop("format", None)
    if type(number) is not int or number < 1:
        raise Malformed("format is not a whole number from 1")
    if number != FORMAT:
        raise Unknown("its format is newer than this release")
    if fields > MOST_FIELDS:
        raise Malformed(f"it has over {MOST_FIELDS} fields")
    event = found.pop("event", None)
    if not isinstance(event, str):
        raise Malformed("event is missing or not text")
    if event not in EVENTS:
        raise Unknown("this release does not know the event")
    known = {}
    for name, read in FIELDS.items():
        if name not in found:
            if name in NEEDED:
                raise Malformed(f"{name} is missing")
            continue
        try:
            known[name] = read(found.pop(name))
        except ValueError:
            raise Malformed(f"{name} is not in its form") from None
    return event, known, sorted(name[:NAME_LENGTH] for name in found)


def receive(raw: bytes) -> dict:
    """Record the event in ``raw`` unless it is recorded already; the answer.

    The look and the write are one transaction that holds the write lock
    (``IMMEDIATE``), so two at once record it once too.
    """
    event, fields, ignored = parse(raw)
    with transaction.atomic():
        recorded = not AuditRecord.objects.filter(
            action=event, actor="host", details__id=fields["id"]
        ).exists()
        if recorded:
            audit.record(
                event,
                actor="host",
                target=fields["to"],
                outcome=EVENTS[event],
                details=fields,
            )
    return {
        "format": FORMAT,
        "event": event,
        "id": fields["id"],
        "recorded": recorded,
        "ignored": ignored,
    }
