"""``ctx``: everything a module's job is given (jobs spec, Module API).

**Writing a job.** A manifest's ``Job.run`` names a function that takes one
``Context`` and does the work::

    def run(ctx: Context) -> str | None:
        key = ctx.credentials["google"]
        phase = ctx.phase("Updating groups", total=len(ctx.config.rules))
        for rule in ctx.config.rules:
            for address in missing_members(rule, key):
                ctx.change("Add to choir", address, "Joined it", loses=False)
                if not ctx.preview:
                    add_member(rule, address, key)
                ctx.count(added=1)
            phase.advance()
        return "Updated 12 groups."

It runs in a process of its own, which ends with it. What it must keep to:

* **A Preview changes nothing.** While ``ctx.preview`` is true the job makes
  no write of any kind: not upstream, not to Sync's own tables (such as the
  current names), and not to a file that outlasts the job. Each one stands
  behind ``if not ctx.preview``. Only the job can see to that, as Sync can't
  tell a read from a write. Sync sees to two things: ``ctx.mail`` sends
  nothing, and ``ctx.state`` forgets its changes when the job ends. A job that
  makes data for others runs inside their Previews, so this holds for it too;
  the dataset itself is no exception, as it goes with the run.
* **No personal data but in ``ctx.change``, ``ctx.mail`` and ``ctx.datasets``.**
  What the job returns, the reason of a ``StepFailed``, and a phase's name and
  message hold no name or address of a person: they stay with the run's
  history, and a reason is copied to other jobs, the log and alerts.
  ``ctx.state`` holds no more of a person than an ID, in its keys as in its
  values.
* **No secrets in anything it says.** Sync replaces the credentials the job
  was given wherever it finds them in an event or in what the job prints, but
  not parts or other forms of them, nor what a library in C prints. An
  exception's text can hold one, or a name: don't log it. Log the exception
  itself with ``exc_info``, of which only the type and the place are sent.
* **Logs and changes have limits.** Past 10,000 log events or 4 MiB of them,
  and past 5,000 changes, the rest is dropped and only counted, those that
  lose nothing first. Fields that
  make a log event longer than 64 KiB are left out.
* **Say of each change whether it loses something**: ``loses=True`` if it
  removes or overwrites what somebody may want back. Those come first in a
  Preview's list, in whatever order the job names them.
* **To fail, raise ``StepFailed``** with a plain reason for the administrator.
  It is no ``Exception``, so an ``except Exception`` around one record doesn't
  swallow it. Any other exception fails the job too, but only its type and
  its place in Sync's code are shown, as its text could hold anything.
* **Three crashes in a row pause the job** until a person turns it back on. Any
  exception but ``StepFailed`` is a crash, an ``OSError`` too, and so is a step
  that took too long, went silent or was killed. So whatever can go wrong
  outside the job, such as a service that can't be reached or answers with an
  error, is caught and raised as ``StepFailed``. A group of nothing but
  ``StepFailed`` counts as one.
* **Each request to a service has a time limit** shorter than the job's stall
  timeout, retries included, or a service that hangs looks like a job that
  does, and counts as a crash.
* **What is missing is never empty.** Something the settings refer to by its
  ID may be gone: a ministry, a group, a calendar. Whatever looks it up raises
  ``MissingReference``, as ``ctx.looking_up`` does for a service's answer, and
  never returns an empty list, which could remove everyone from a group. Catch
  it around each whole rule, which writes only once it has read all it needs,
  and go on with the next. The step fails all the same, with a reason that
  names what is missing and the rules that use it.
* **A failure of one record is the job's to handle.** It is an ordinary
  exception, such as one message that can't be sent: catch it, count it with
  ``ctx.count(errors=1)`` and go on. A missing credential, or mail that isn't
  set up, would fail every record, so those end the job.
* **An email that fails is not the end.** ``ctx.mail.send`` raises
  ``MailNotSent`` or ``MailUnsure`` for one message, after trying for up to a
  minute. Catch both, ``ctx.count(errors=1)`` and go on: what the job changed
  stays changed, and uncaught they are a crash. Never send the message of a
  ``MailUnsure`` again. Where no message at all can be sent, the step fails by
  itself.
* **Show that it is alive.** A job that reports nothing for its stall timeout
  is stopped. ``phase.advance`` and ``ctx.count`` count, and ``ctx.log``
  doesn't; ``ctx.heartbeat`` is for work with nothing else to say. Call it when
  something was done, never from a timer, which would hide a call that hangs.
* **It can be stopped at any time.** An exception that is no ``Exception`` is
  then raised in it. Clean up in ``finally`` or ``with``, where ``ctx`` still
  works, within 30 seconds, or 5 when Sync itself is stopping. If the job
  catches the exception and goes on, the next call of ``ctx`` raises it again.
* **Threads live in a ``with`` block that ends them**, such as a
  ``ThreadPoolExecutor``'s, so none outlives the job. Only the main thread
  calls ``ctx``, and another is refused: give a thread the values it needs,
  and report what it returns. ``ctx.log`` works in any thread.
* **It starts no process**, as Sync could not be sure to stop it.
"""

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import datetime
from functools import cached_property
from typing import Any
from zoneinfo import ZoneInfo

from django.db import DatabaseError, OperationalError, transaction
from django.utils import timezone

from parishkit.logging import _jsonable
from parishkit.sync import mail
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.logbook import redact
from parishkit.sync.logbook.handler import is_secret_name
from parishkit.sync.modules import names, registry, storage
from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel
from parishkit.sync.secrets import slots

from . import schedule
from .datasets import Datasets
from .errors import MailNotSent, MailUnsure, StepFailed, Stopped
from .missing import MissingReference
from .models import PreviewDocument, Step
from .protocol import (
    TEXT,
    Change,
    Counts,
    Event,
    Heartbeat,
    Log,
    Progress,
    encode,
    scrub,
)
from .traces import where
from .wanted import Wanted, wanted

# Progress, counts and heartbeats are each sent at most this often, in
# seconds. It is well under the shortest stall timeout, 1 second.
EVERY = 0.25
# The most one value of ``ctx.state`` may take as JSON, in bytes, and the most
# all of a module's keys and values may take.
MAX_STATE = 64 * 1024
MAX_STATE_IN_ALL = 1024 * 1024
# The longest key of ``ctx.state`` (``StateEntry.key``).
MAX_KEY = 200
# A shorter text is no secret, and replacing it would garble every message.
SHORTEST_SECRET = 6
# How long a change of ``ctx.state`` goes on trying while the database is
# locked, in seconds. Each try waits ``worker.LOCK_WAIT``, and TERM is seen
# between two.
STATE_WAIT = 20
# Loggers that put an exception's text into their messages unasked: asyncio's
# for a task nobody waited for, Django's for a signal or ``on_commit``.
TELLTALES = {"asyncio", "django"}


def secret_parts(value: Any, secret: bool = False) -> Iterator[str]:
    """The texts at any depth of a credential's JSON value that stand under a
    name for a secret. An object is judged by its own names, as what is under
    ``key`` in a Google service account's also holds its address."""
    if isinstance(value, str) and secret:
        yield value
    elif isinstance(value, dict):
        for name, part in value.items():
            yield from secret_parts(part, is_secret_name(name))
    elif isinstance(value, list):
        for part in value:
            yield from secret_parts(part, secret)


class Outbox:
    """Sends events, each scrubbed of the credentials the job was given.

    ``check`` is called at each use of ``ctx``, and raises if the job may not
    use it now (``worker.Term.check``).
    """

    def __init__(
        self, write: Callable[[bytes], None], check: Callable[[], None] = lambda: None
    ):
        self.check = check
        self._write = write
        # The longest first, as one may hold another.
        self._secrets: list[str] = []
        self._sent: dict[type[Event], float] = {}
        self._waiting: dict[type[Event], dict[str, Any]] = {}

    def hide(self, value: str) -> None:
        """Never send this credential: the whole value, and each secret part
        of one that is JSON, such as a private key. Each is hidden as it is,
        as JSON spells it, and line by line."""
        found = {value}
        with suppress(ValueError, RecursionError):
            found.update(secret_parts(json.loads(value)))
        forms = set(self._secrets)
        for secret in found:
            forms |= {secret, json.dumps(secret)[1:-1]}
            # The lines that mark a key's start and end are no secret.
            forms |= {ln for ln in secret.splitlines() if not ln.startswith("-----")}
        long = [form for form in forms if len(form) >= SHORTEST_SECRET]
        self._secrets = sorted(long, key=len, reverse=True)

    def clean(self, text: str) -> str:
        """Text without the credentials, for what is no event."""
        return scrub(text, self._secrets)

    def cut(self, data: bytes, most: int) -> int:
        """Where to cut a line that may still go on, so that what is before can
        be cleaned on its own: no credential that begins there ends after. It
        is 0 up to ``most`` bytes and the length of the longest credential,
        as more may come."""
        secrets = [each.encode("utf-8", "backslashreplace") for each in self._secrets]
        longest = max(map(len, secrets), default=0)
        if len(data) <= most + longest:
            return 0
        # One that begins before this has ended by now.
        end = len(data) - max(longest - 1, 0)
        # Not within a character.
        while 0 < end < len(data) and data[end] & 0xC0 == 0x80:
            end -= 1
        while end > 0:
            across = [
                data.find(each, max(0, end - len(each) + 1), end + len(each) - 1)
                for each in secrets
            ]
            if not (begins := [at for at in across if at >= 0]):
                return end
            end = min(begins)
        # Nothing but one in the other, which no real credential makes.
        return len(data)

    def send(self, kind: type[Event], **fields: Any) -> None:
        """Send an event now. A wrong value raises ``ValueError``."""
        self._write(encode(kind(**scrub(fields, self._secrets))))

    def latest(self, kind: type[Event], *, now: bool = False, **fields: Any) -> None:
        """Send an event that replaces the last of its kind, but unless
        ``now`` not too often: one that comes too soon waits for the next or
        ``flush``."""
        kind(**fields)  # a wrong value is refused even if it is never sent
        self._waiting[kind] = fields
        if now or time.monotonic() - self._sent.get(kind, -EVERY) >= EVERY:
            self._deliver(kind)

    def flush(self) -> None:
        """Send what waits."""
        for kind in list(self._waiting):
            self._deliver(kind)

    def _deliver(self, kind: type[Event]) -> None:
        """Send what waits of one kind. It waits until it has been written, as
        a stop can interrupt that."""
        self.send(kind, **self._waiting[kind])
        self._waiting.pop(kind, None)
        self._sent[kind] = time.monotonic()


class EventHandler(logging.Handler):
    """Sends each log record as a ``log`` event. An exception logged with one
    gives its type and ``where``, never its text, and a message of one of the
    ``TELLTALES`` is replaced."""

    def __init__(self, outbox: Outbox):
        super().__init__()
        self._outbox = outbox

    def emit(self, record: logging.LogRecord) -> None:
        """Send one record. A failure to must not stop the job, and
        ``handleError`` would print the record's arguments."""
        try:
            fields = redact(_jsonable(getattr(record, "fields", None) or {}))
            if not isinstance(fields, dict):
                fields = {"value": fields}
            if record.exc_info and (error := record.exc_info[1]) is not None:
                fields["exception"] = type(error).__name__
                fields["where"] = where(error)
            library = record.name.split(".")[0]
            if library in TELLTALES:
                message = f"A message from {library}, left out as it can hold data."
                fields.setdefault("where", f"{record.module}:{record.lineno}")
            else:
                message = record.getMessage()
            self._outbox.send(
                Log,
                level=min(max(record.levelno, 1), 50),
                msg=message,
                fields=fields,
            )
        except Exception as error:
            # If this fails too, the pipe is gone and nobody listens.
            with suppress(Exception):
                self._outbox.send(
                    Log,
                    level=logging.WARNING,
                    msg=f"A log record was lost ({type(error).__name__}).",
                    fields={"where": f"{record.module}:{record.lineno}"},
                )


class Credentials:
    """The module's credential slots, by name: its own and those it names in
    ``core_credentials``. Each value is text, read when it is asked for, so
    ask once, before a loop. By kind (``secrets.kinds``):

    * ``api_key`` and ``slack_token``: the key or token itself.
    * ``google_service_account``: JSON with ``key``, Google's key file as an
      object, and ``subject``, the address of the account it acts as.
    * ``oauth``: JSON with ``client_id``, ``client_secret``,
      ``access_token``, ``refresh_token``, ``expires_at`` and
      ``refresh_expires_at``, the last two in ISO 8601 or null.
    """

    def __init__(self, manifest: Manifest, outbox: Outbox, preview: bool = False):
        self._manifest = manifest
        self._outbox = outbox
        self._preview = preview

    def __getitem__(self, name: str) -> str:
        """The credential in slot ``name``. The step fails, with a plain
        reason, when there is none that can be used. A Preview gets them for
        a module that is off, too."""
        self._outbox.check()
        owner = self._owner(name)
        try:
            value = slots.value_for(owner, name, for_preview=self._preview)
        except slots.SlotUnavailable as error:
            raise StepFailed(str(error)) from None
        self._outbox.hide(value)
        return value

    def get(self, name: str) -> str | None:
        """The same, or None when there is none that can be used: for a slot
        that isn't ``required``."""
        try:
            return self[name]
        except StepFailed:
            return None

    def __contains__(self, name: str) -> bool:
        """Whether slot ``name`` has a credential that can be used."""
        return self.get(name) is not None

    def _owner(self, name: str) -> str:
        """Whose slot it is. One the manifest doesn't name is a mistake in
        the module."""
        if name in self._manifest.credentials:
            return self._manifest.name
        if name in self._manifest.core_credentials:
            return slots.CORE
        raise KeyError(f"The manifest names no credential slot {name!r}.")


class State:
    """What the module remembers between runs that isn't config, such as the
    date of its last report. Each value is plain JSON data.

    Neither a key nor a value holds more of a person than an ID, such as a
    ParishSoft member's. A value takes at most ``MAX_STATE`` bytes, and all of
    the module's keys and values ``MAX_STATE_IN_ALL``; the number of keys has
    no limit. So delete what is no longer needed.

    A change is stored at once, for good: a job that fails later keeps it. So
    make it after the work it stands for. In a Preview it is kept only until
    the job ends, and the job sees it until then.
    """

    def __init__(self, module: str, preview: bool, outbox: Outbox):
        self._module = module
        self._preview = preview
        self._outbox = outbox
        # A Preview's changes, as JSON. None is a key that was deleted.
        self._unsaved: dict[str, str | None] = {}
        # What all keys and values take with those, once there are any.
        self._total: int | None = None

    def get(self, key: str, default: Any = None) -> Any:
        """The value under ``key``, or ``default`` if there is none."""
        self._check(key)
        if key not in self._unsaved:
            return storage.state.get(self._module, key, default)
        stored = self._unsaved[key]
        return default if stored is None else json.loads(stored)

    def set(self, key: str, value: Any) -> None:
        """Remember ``value`` under ``key``, in place of what was there."""
        self._check(key)
        try:
            stored = json.dumps(value, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ValueError("The value isn't plain JSON data.") from None
        if len(stored) > MAX_STATE:
            raise ValueError(f"The value is over {MAX_STATE} bytes of JSON.")
        size = len(key) + len(stored)
        if self._preview:
            self._try_out(key, stored, size)
            return

        def store():
            """In one transaction, as two jobs of the module may run at once."""
            self._refuse_over(storage.state.size(self._module, [key]) + size)
            storage.state.set(self._module, key, json.loads(stored))

        self._when_unlocked(store)

    def delete(self, key: str) -> None:
        """Forget ``key``, if there is one."""
        self._check(key)
        if self._preview:
            self._try_out(key, None, 0)
        else:
            self._when_unlocked(lambda: storage.state.delete(self._module, key))

    def keys(self) -> list[str]:
        """All the module's keys, in order."""
        self._outbox.check()
        stored = set(storage.state.keys(self._module)) - self._unsaved.keys()
        return sorted(
            stored | {key for key, value in self._unsaved.items() if value is not None}
        )

    def _check(self, key: str) -> None:
        """Refuse a key that can't be stored, the same in a Preview."""
        self._outbox.check()
        if (
            not isinstance(key, str)
            or not 0 < len(key) <= MAX_KEY
            or not key.isprintable()
        ):
            raise ValueError(
                f"A state key is printable text of 1 to {MAX_KEY} characters."
            )

    def _when_unlocked(self, change: Callable[[], None]) -> None:
        """Make a change in one transaction, and try for ``STATE_WAIT`` while
        the database is locked: a job whose mail is sent must record it."""
        end = time.monotonic() + STATE_WAIT
        while True:
            self._outbox.check()
            try:
                with transaction.atomic():
                    return change()
            except OperationalError as error:
                code = getattr(error.__cause__, "sqlite_errorcode", 0) & 0xFF
                if code != sqlite3.SQLITE_BUSY or time.monotonic() >= end:
                    raise
            # In case SQLite said so without waiting.
            time.sleep(0.05)

    def _try_out(self, key: str, stored: str | None, size: int) -> None:
        """Keep a Preview's change, of a key that then takes ``size``."""
        if self._total is None:
            self._total = storage.state.size(self._module)
        before = self._unsaved.get(key)
        if key not in self._unsaved:
            saved = storage.state.get(self._module, key, missing := object())
            before = None if saved is missing else json.dumps(saved)
        was = 0 if before is None else len(key) + len(before)
        total = self._total - was + size
        if stored is not None:
            self._refuse_over(total)
        self._unsaved[key], self._total = stored, total

    def _refuse_over(self, size: int) -> None:
        """Refuse a change that takes the module's state over its limit."""
        if size > MAX_STATE_IN_ALL:
            raise ValueError(
                f"The module's state would be over {MAX_STATE_IN_ALL} bytes."
            )


def named(people: list[str]) -> str:
    """These addresses as one ``whom``, with the number of those that don't
    fit in it."""
    whom = ", ".join(people)
    shown = min(len(people), TEXT["whom"])
    while len(whom) > TEXT["whom"] and shown > 1:
        shown -= 1
        whom = f"{', '.join(people[:shown])} and {len(people) - shown} more"
    return whom


# What one job may send, so that a mistake can't write to the whole parish.
MOST_ADDRESSES = 50  # of one message
MOST_MESSAGES = 300  # of one step
# How long ``Mail.send`` tries one message, and the seconds between two tries.
MAIL_SECONDS, MAIL_PAUSE = 60.0, 5.0


class Mail:
    """Sends email through the account that the administrator chose
    (``parishkit.sync.mail``)."""

    def __init__(self, outbox: Outbox, preview: bool):
        self._outbox = outbox
        self._preview = preview
        self._sender: mail.Sender | None = None  # once a message needs it
        self._messages = 0
        # Whether the last message got through. After one that didn't in all
        # of its time the next ones get one try each, or a long list would
        # take hours to fail.
        self._patient = True

    def send(
        self,
        *,
        to: Iterable[str],
        subject: str,
        text: str = "",
        html: str = "",
        cc: Iterable[str] = (),
    ) -> None:
        """Send one message, from the address in Sync's settings. In a
        Preview it is listed as a change instead. Everybody sees who else gets it:
        there are no hidden recipients yet (providers spec, Mail).

        The step fails if mail isn't set up, if Google doesn't take the
        account, or after ``MOST_MESSAGES``. A problem with this message alone
        is an ordinary exception: ``MailNotSent``, ``MailUnsure``, or
        ``ValueError`` for more than ``MOST_ADDRESSES``. A message that surely
        wasn't sent is tried again for up to ``MAIL_SECONDS``.

        **A job that was stopped can run again from its start,** and would send
        the same message a second time. So before sending, note in
        ``ctx.state`` what this message reports, and leave that out next time.
        """
        self._outbox.check()
        if any(isinstance(people, str) for people in (to, cc)):
            raise TypeError("to and cc are lists of addresses.")
        to, cc = [*to], [*cc]  # each may be read only once
        people = [*to, *cc]
        if not people or not (text or html):
            raise ValueError("A message needs somebody to go to, and a body.")
        if len(people) > MOST_ADDRESSES:
            raise ValueError(f"A message goes to at most {MOST_ADDRESSES} addresses.")
        if self._messages >= MOST_MESSAGES:
            raise StepFailed(
                f"This job wanted to send more than {MOST_MESSAGES} emails in one "
                "run. Sync stops there, in case it is a mistake."
            )
        self._messages += 1
        if self._preview:
            self._outbox.send(
                Change, what=f"Send the email “{subject}”", whom=named(people), why=""
            )
            return
        self._deliver(
            {"to": to, "cc": cc, "subject": subject, "text": text, "html": html}
        )

    def _deliver(self, message: dict[str, Any]) -> None:
        """Send one message, trying again only while it surely wasn't sent."""
        from parishkit.email.gmail_api import GmailError

        ends = time.monotonic() + (MAIL_SECONDS if self._patient else mail.SECONDS)
        while True:
            try:
                if self._sender is None:
                    self._sender = mail.sender(self._outbox.hide)
                left = ends - time.monotonic()
                self._try(message, min(mail.SECONDS, left))
                self._patient = True
                return
            except mail.NotSetUp as error:
                raise StepFailed(str(error)) from None
            except GmailError as error:
                words = str(error)
                if error.code in mail.SETUP:
                    raise StepFailed(f"Sync can't send email. {words}") from None
                if error.perhaps_sent:
                    mail.LOGGER.warning("An email was perhaps not sent. %s", words)
                    raise MailUnsure(words) from None
                pause = max(MAIL_PAUSE, error.retry_after or 0)
                again = error.code in mail.AGAIN
                late = time.monotonic() + pause + MAIL_PAUSE > ends
                if not again or late or not self._patient:
                    self._patient = self._patient and not again
                    mail.LOGGER.warning("An email was not sent. %s", words)
                    raise MailNotSent(words) from None
            self._outbox.latest(Heartbeat)
            time.sleep(pause)

    def _try(self, message: dict[str, Any], seconds: float) -> None:
        """Try once, and log that it was sent, or that a stop came meanwhile:
        nobody knows then whether it was."""
        try:
            self._sender.send(**message, seconds=seconds)
            count = len(message["to"]) + len(message["cc"])
            mail.LOGGER.info(
                "Sent an email to %d %s.",
                count,
                "address" if count == 1 else "addresses",
            )
        except Stopped:
            mail.LOGGER.warning(
                "The job was stopped while it sent an email, which was perhaps sent."
            )
            raise


class Phase:
    """One part of the work, with its progress bar (``Context.phase``)."""

    def __init__(self, outbox: Outbox, name: str, total: int | None, unit: str):
        self._outbox = outbox
        self._name, self._total, self._unit = name, total, unit
        self._done = 0
        outbox.flush()
        self._report("", now=True)

    def advance(self, n: int = 1, message: str = "") -> None:
        """``n`` more are done. ``message`` says what is being done now."""
        self._outbox.check()
        if type(n) is not int or n < 0:
            raise ValueError("A phase advances by a whole number, 0 or more.")
        self._done += n
        self._report(message, now=self._done == self._total)

    def _report(self, message: str, now: bool) -> None:
        """Send how far it is."""
        self._outbox.latest(
            Progress,
            now=now,
            phase=self._name,
            done=self._done,
            total=self._total,
            unit=self._unit,
            message=message,
        )


class Context:
    """What one step's job may use. See the module's docstring for its rules.

    ``config``: the module's settings, as its ``config_model``. They are those
    in force when the step started, or in a Preview the edits being tried.
    ``credentials``: see ``Credentials``. ``datasets``: what other jobs of the
    run made, and what this one makes; see the docstring of ``datasets.py``.
    ``state``: see ``State``. ``mail``: see ``Mail``. ``zone``: the parish's
    time zone.
    ``module``: the module's name. ``config_revision``: the number of the
    settings in ``config``, or None for a Preview's edits.
    ``wanted``: for a job that makes data, what the jobs that read it want.
    ``preview``: whether this is a dry run, which changes nothing.
    ``preview_record``: the id of the record a Preview is of, for the job to
    limit itself to it. None for one of the module's own settings, in a job
    that only makes data for the Preview, and outside a Preview.
    ``log``: a standard logger. ``extra={"fields": {...}}`` adds data.
    """

    config: ConfigModel
    credentials: Credentials
    datasets: Datasets
    state: State
    mail: Mail
    preview: bool
    preview_record: str | None
    log: logging.Logger

    def __init__(
        self,
        manifest: Manifest,
        config: ConfigModel,
        outbox: Outbox,
        *,
        run: int,
        config_revision: int | None = None,
        preview: bool = False,
        preview_record: str | None = None,
    ):
        self._outbox = outbox
        self._cant_store = False  # what is missing (``looking_up``)
        self._counts = dict.fromkeys(
            ("added", "removed", "updated", "unchanged", "errors"), 0
        )
        self._manifest = manifest
        self._run = run
        self.module = manifest.name
        self.config = config
        self.config_revision = config_revision
        self.preview = preview
        self.preview_record = preview_record
        self.credentials = Credentials(manifest, outbox, preview)
        self.datasets = Datasets(manifest, run, outbox.check)
        self.state = State(manifest.name, preview, outbox)
        self.mail = Mail(outbox, preview)
        self.log = logging.getLogger(f"parishkit.sync.module.{manifest.name}")

    @cached_property
    def zone(self) -> ZoneInfo:
        """The parish's time zone, UTC until one is saved. The step fails if
        this server doesn't know the one saved: another would give wrong
        times. A job that doesn't ask for it still runs."""
        self._outbox.check()
        # ``CoreSettings.load`` would store a row that is missing.
        saved = CoreSettings.objects.filter(pk=1).first() or CoreSettings()
        try:
            return schedule.zone(saved.zone)
        except schedule.UnknownZone as unknown:
            raise StepFailed(str(unknown)) from None

    @cached_property
    def wanted(self) -> Wanted:
        """What the jobs of this run that read this module's data want of it
        (``jobs.wanted``). It is worked out when it is first asked for, and
        stays the same for the whole step."""
        self._outbox.check()
        return wanted(self._run, self._manifest)

    def phase(self, name: str, total: int | None = None, unit: str = "") -> Phase:
        """Begin the next part of the work, in place of the last. ``total``
        is how many ``unit`` ("pages") it has, if that is known."""
        self._outbox.check()
        return Phase(self._outbox, name, total, unit)

    def count(
        self,
        *,
        added: int = 0,
        removed: int = 0,
        updated: int = 0,
        unchanged: int = 0,
        errors: int = 0,
    ) -> None:
        """Add to what the run's page says the job did, or in a Preview would
        do. ``errors`` are single failures that did not stop it."""
        self._outbox.check()
        more = (added, removed, updated, unchanged, errors)
        if any(type(n) is not int or n < 0 for n in more):
            raise ValueError("Counts go up by a whole number, 0 or more.")
        for name, n in zip(self._counts, more, strict=True):
            self._counts[name] += n
        self._outbox.latest(Counts, **self._counts)

    def saw(
        self,
        kind: str,
        found: Mapping[int | str, names.Found],
        *,
        asked: datetime,
        complete: bool,
        gone: Iterable[int | str] = (),
        check: Callable[[], None] = lambda: None,
    ) -> None:
        """Store what a service calls the entities of ``kind``, and which of
        them are missing (``names.saw``, which says what each argument is).
        ``asked`` is taken before the request is sent, and ``complete`` is
        only for a service's whole list. ``check`` raises if the answer may not
        be used any more, such as after a change of the credential. It is called
        in the transaction that stores, so nothing can change in between. In a
        Preview it does nothing."""
        self._outbox.check()
        if not self.preview:

            def store():
                """Called within one transaction."""
                check()
                names.saw(kind, found, asked=asked, complete=complete, gone=gone)

            self.state._when_unlocked(store)

    @contextmanager
    def looking_up(
        self, kind: str, entity_id: int | str, *, gone: Callable[[Exception], bool]
    ) -> Iterator[None]:
        """Ask a service about one entity in this block. ``gone`` says of an
        exception whether the service says with it that there is no such
        entity: it is then stored as missing, and ``MissingReference`` is
        raised in its place. Any other passes::

            with ctx.looking_up("calendar", rule.calendar, gone=not_found):
                events = list_events(service, rule.calendar)

        So the block holds only calls whose "not found" means the entity
        itself, and not an event in it. What a refusal or an outage says is
        never ``gone``.
        """
        self._outbox.check()
        asked = timezone.now()
        try:
            yield
        except MissingReference:
            raise
        except Exception as error:
            if not gone(error):
                raise
            missing = MissingReference(kind, entity_id)
            # The clock may have been put back since, and no time may be ahead.
            asked = min(asked, timezone.now())
            if not self._cant_store:
                try:
                    self.saw(kind, {}, asked=asked, complete=False, gone=[entity_id])
                except DatabaseError:
                    # The step fails for what is missing, not for this. It isn't
                    # tried for the next: each would wait for a locked database,
                    # and the next run finds them missing too.
                    self._cant_store = True
                    self.log.warning(
                        "Sync couldn't store what is missing.", exc_info=True
                    )
            self.heartbeat()  # it may have waited, and a job says nothing of this
            raise missing from None

    def change(self, what: str, whom: str, why: str, *, loses: bool) -> None:
        """List one thing a Preview would do: what, to whom, and why, and
        whether it removes or overwrites something. Outside a Preview it does
        nothing, so a job can call it either way."""
        self._outbox.check()
        if self.preview:
            self._outbox.send(Change, what=what, whom=whom, why=why, loses=loses)

    def heartbeat(self) -> None:
        """Say that something was done, such as a page fetched."""
        self._outbox.check()
        self._outbox.latest(Heartbeat)


def context_for(step: Step, outbox: Outbox) -> Context:
    """The ``ctx`` of a step that has started, or ``StepFailed`` with the
    reason its module can't run.

    Its config is the revision ``queue.start`` put on the step, so one saved
    since changes nothing. In a Preview of the step's own module it is the
    unsaved document instead.
    """
    try:
        manifest = registry.get(step.module)
    except registry.UnknownModule:
        raise StepFailed("This job is no longer part of Sync.") from None
    record = None
    try:
        if step.config_revision is not None:
            _, config = storage.current(step.module, step.config_revision)
        else:
            edits = PreviewDocument.objects.filter(
                run=step.run_id, module=step.module
            ).first()
            if not step.preview or edits is None:
                raise StepFailed("The settings to run with are gone.")
            record = edits.record or None
            config = storage.validated(
                manifest, registry.tree(step.module), edits.document
            )
    except storage.Invalid:
        # Its own text is for a page that shows each problem.
        raise StepFailed("The edits don't pass the module's checks.") from None
    except storage.Refused as refusal:
        raise StepFailed(refusal.message) from None
    return Context(
        manifest,
        config,
        outbox,
        run=step.run_id,
        config_revision=step.config_revision,
        preview=step.preview,
        preview_record=record,
    )
