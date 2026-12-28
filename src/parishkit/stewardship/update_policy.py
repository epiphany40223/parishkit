"""The update settings' file, read and written by the portal (*Proposed, #3214*;
the host-tooling spec, HT-R-029 and P-9).

The updater, which runs on the server as root, reads this file to know when it
may look for a release and install one. The file is the only truth: the
portal keeps no copy in its database. ``accounts.update_settings`` saves it for
an Administrator and records the audit event.

- ``read`` takes the file as untrusted, as the updater does: what is wrong with
  it is an answer (``Found``), never an exception.
- ``problem`` is the form that the updater accepts. The portal may not import
  the updater's own code, so the form is repeated here, and
  ``tests/stewardship/host/test_policy_form.py`` compares the two.
- ``editing`` holds a lock on the directory, so that two web processes never
  write at once. ``Edit.replace`` writes the new file beside the old one and
  renames it, so nobody ever reads half a file. Whatever then fails before the
  ``with`` block ends, a failed database commit too, puts the old file back.

A process killed outright, or a power cut, puts nothing back. Killed before the
rename, the old settings hold; after it, the new ones; and the next save removes
what was left beside the file. Only a file that could not be used is moved aside
first, since its content may be unreadable here: killed between those two
renames, there is no file, and the updater goes on as for a missing one.

``runtime_topology`` and ``service_boundaries`` take ``DIRECTORY`` from
here before Django is set up, so nothing imported here at the top needs it.
"""

import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

DIRECTORY = Path("/etc/parishkit-stewardship/policy")
NAME = "update-policy.json"
# What a save writes beside the file, and what the file was before it.
NEW, OLD = f".{NAME}.new", f".{NAME}.old"
# The one form of the file this release knows, and the most it may hold.
FORMAT = 1
LIMIT = 4096
# How deeply the updater lets lists and objects nest.
DEPTH = 500
HOURLY, DAILY, WEEKLY = CADENCES = ("hourly", "daily", "weekly")
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
MOST_DAYS = 30
# The fields the file keeps in its ``window``.
WINDOW = ("start", "end", "time_zone")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
# The shortest window, in minutes.
SHORTEST = 60
# How long a save waits, in seconds, for another one to end.
WAIT = 5
# What ``Found.state`` says.
MISSING, DAMAGED, NEWER, KNOWN = "missing", "damaged", "newer", "known"
# What ``CannotSave.reason`` says: another save is under way; the directory is
# not ready for the portal (``writable``); no space; the file would be above
# ``LIMIT`` with the fields kept; it is of another format; or anything else.
BUSY, NOT_READY, FULL = "busy", "not_ready", "full"
TOO_LARGE, NEWER_FORMAT, REFUSED = "too_large", "newer_format", "refused"
# The audit event's one line for the settings (``line``). The database holds
# the same pattern (stewardship_context_action_v1), and a test compares them.
_TIME = "([01][0-9]|2[0-3]):[0-5][0-9]"
LINE = (
    "check=(on|off) install=(on|off) "
    f"cadence=((hourly|daily) day=none|weekly day=({'|'.join(WEEKDAYS)})) "
    f"window={_TIME}-{_TIME} "
    "zone=[A-Za-z0-9_+-]{1,32}(/[A-Za-z0-9_+-]{1,32}){0,2} "
    "wait=([12]?[0-9]|30) hold=(on|off)"
)


class InvalidSettings(ValueError):
    """Settings the updater would refuse; ``field`` names the wrong one."""

    def __init__(self, field):
        super().__init__(f"The update setting {field} is not valid.")
        self.field = field


class CannotSave(Exception):
    """The file cannot be written here now; ``reason`` is why, in one of the
    words above (``BUSY`` and on)."""

    def __init__(self, message="", reason=REFUSED):
        super().__init__(message)
        self.reason = reason


class SaveBusy(CannotSave):
    """Another save did not end within ``WAIT`` seconds."""

    def __init__(self, message=""):
        super().__init__(message, BUSY)


class FileChanged(Exception):
    """The file is not the one that was looked at any more."""


@dataclasses.dataclass(frozen=True)
class Settings:
    """What an Administrator chose. ``start`` and ``end`` are ``HH:MM`` in
    ``time_zone``; ``weekday`` is a day's name for the weekly cadence."""

    check: bool
    install: bool
    cadence: str
    start: str
    end: str
    time_zone: str
    deferral_days: int
    campaign_hold: bool
    weekday: str | None = None

    def fields(self):
        """The file's fields that say this."""
        fields = {"format": FORMAT, **dataclasses.asdict(self)}
        window = {name: fields.pop(name) for name in WINDOW}
        return {**fields, "window": window}


@dataclasses.dataclass(frozen=True)
class Found:
    """What is at the file's name. ``state`` is ``MISSING``, ``DAMAGED`` (the
    updater would not use it, or this process cannot read it), ``NEWER`` (of
    another ``FORMAT``: shown as such, never replaced) or ``KNOWN``, when
    ``settings`` and ``saved_at`` say what it holds and since when.

    A directory that the updater does not trust makes any file, and none,
    ``DAMAGED``, and ``writable`` is False then.

    ``mark`` tells one file from another: it goes with the settings a person
    reviews, and a save refuses if it is another one by then."""

    state: str
    mark: str
    settings: Settings | None = None
    saved_at: datetime | None = None
    fields: dict | None = dataclasses.field(default=None, repr=False)
    content: bytes | None = dataclasses.field(default=None, repr=False)

    @property
    def untrusted(self):
        """Whether the directory is one that the updater does not trust, or that
        can't be opened here: ``read`` gives this mark for no other."""
        return self.state == self.mark == DAMAGED


def problem(fields):
    """The name of the first field that is wrong in the file's ``fields``, or
    None: the form of ``hosttools.policy.problem``. The portal's time zones
    are its own fixed list, so that no other text gets in."""
    if not isinstance(fields, dict):
        return "fields"
    if type(fields.get("format")) is not int or fields["format"] != FORMAT:
        return "format"
    for name in ("check", "install", "campaign_hold"):
        if not isinstance(fields.get(name), bool):
            return name
    if fields.get("cadence") not in CADENCES:
        return "cadence"
    weekday = fields.get("weekday")
    if weekday not in WEEKDAYS and (fields["cadence"] == WEEKLY or weekday is not None):
        return "weekday"
    days = fields.get("deferral_days")
    if type(days) is not int or not 0 <= days <= MOST_DAYS:
        return "deferral_days"
    window = fields.get("window")
    if not isinstance(window, dict):
        return "window"
    for name in ("start", "end"):
        value = window.get(name)
        if not isinstance(value, str) or not CLOCK.fullmatch(value):
            return name
    start, end = (
        int(window[name][:2]) * 60 + int(window[name][3:]) for name in ("start", "end")
    )
    # Equal times are the whole day.
    if 0 < (end - start) % (24 * 60) < SHORTEST:
        return "window"
    return None if _known_zone(window.get("time_zone")) else "time_zone"


def _known_zone(name):
    """Whether ``name`` is one of the portal's time zones. It is only looked up in
    their list, never given to ``zoneinfo``, which a name of very many parts makes
    raise ``RecursionError``."""
    from .schema_primitives import timezone_names

    return isinstance(name, str) and name in timezone_names()


def checked(settings):
    """``settings`` as a save writes them, or ``InvalidSettings``: the time zone
    under its present name, since a server may lack the old ones
    (``US/Eastern``), and a day for the weekly cadence alone."""
    from .schema_primitives import canonical_timezone

    wrong = problem(settings.fields())
    if wrong is not None:
        raise InvalidSettings(wrong)
    return dataclasses.replace(
        settings,
        time_zone=canonical_timezone(settings.time_zone),
        weekday=settings.weekday if settings.cadence == WEEKLY else None,
    )


def settings_of(fields):
    """The ``Settings`` in ``fields``, or None when ``problem`` finds one."""
    if problem(fields) is not None:
        return None
    window = fields["window"]
    names = {each.name for each in dataclasses.fields(Settings)}
    known = {name: value for name, value in fields.items() if name in names}
    return Settings(**known | {name: window[name] for name in WINDOW})


def line(settings):
    """The settings as the audit event holds them (``LINE``)."""
    said = checked(settings)
    values = {
        "check": _on_off(said.check),
        "install": _on_off(said.install),
        "cadence": said.cadence,
        "day": said.weekday or "none",
        "window": f"{said.start}-{said.end}",
        "zone": said.time_zone,
        "wait": said.deferral_days,
        "hold": _on_off(said.campaign_hold),
    }
    return " ".join(f"{name}={value}" for name, value in values.items())


def line_values(text):
    """The values of a ``line`` by name, or None for any other text."""
    if type(text) is not str or not re.fullmatch(LINE, text):
        return None
    values = dict(item.split("=", 1) for item in text.split(" "))
    return values if _known_zone(values["zone"]) else None


def _on_off(value):
    """A switch in the audit line's words."""
    return "on" if value else "off"


def read(directory=None):
    """What is at the file's name now, as ``Found``. Never raises for the file.
    ``directory`` is a test's own."""
    try:
        with _opened(directory) as fd:
            return _found(fd) if _owned(os.fstat(fd)) else Found(DAMAGED, DAMAGED)
    except FileNotFoundError:
        return Found(MISSING, MISSING)
    except OSError:
        return Found(DAMAGED, DAMAGED)


def writable(directory=None):
    """Whether the file's directory is ready for a save: there, one that the
    updater trusts and this process may write in, and with no directory where a
    save puts a file, which only a person removes."""
    path = directory or DIRECTORY
    try:
        with _opened(path) as fd:
            ready = _owned(os.fstat(fd))
            blocked = any(_is_directory(fd, name) for name in (NAME, NEW, OLD))
    except OSError:
        return False
    return ready and not blocked and os.access(path, os.W_OK | os.X_OK)


def _owned(there):
    """Whether the updater trusts what ``there`` describes, the directory or the
    file: root's or the portal's own, and written by no other account."""
    return there.st_uid in (0, os.geteuid()) and not there.st_mode & 0o022


def _is_directory(fd, name):
    """Whether a directory has ``name`` in the directory open as ``fd``."""
    try:
        there = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return stat.S_ISDIR(there.st_mode)


@contextlib.contextmanager
def _opened(directory):
    """The file's directory, open; everything in it is reached through this."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(directory or DIRECTORY, flags)
    try:
        yield fd
    finally:
        os.close(fd)


def _found(fd):
    """``Found`` for the directory open as ``fd``."""
    try:
        there = os.stat(NAME, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return Found(MISSING, MISSING)
    except OSError:
        return Found(DAMAGED, DAMAGED)
    # A file that cannot be used has no content to know it by. Not its change
    # time, which moving it aside and back alters.
    identity = (there.st_ino, there.st_size, there.st_mtime_ns)
    mark = _digest(repr((*identity, there.st_mode, there.st_uid)).encode())
    try:
        content, saved = _content(fd)
        fields = _parsed(content)
    except FileNotFoundError:
        return Found(MISSING, MISSING)
    except (OSError, ValueError, RecursionError):
        return Found(DAMAGED, mark)
    settings = settings_of(fields)
    if settings is not None:
        return Found(KNOWN, _digest(content), settings, saved, fields, content)
    number = fields.get("format") if isinstance(fields, dict) else None
    newer = type(number) is int and number != FORMAT
    return Found(NEWER if newer else DAMAGED, mark)


def _digest(content):
    """A SHA-256 as text."""
    return hashlib.sha256(content).hexdigest()


def _content(fd):
    """The file's bytes and when they were written; ``ValueError`` for a file
    that the updater refuses: no plain file, one with another name, one of
    another account or that others may write, or one above ``LIMIT``. No link
    is followed, and a pipe is not waited for."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    file = os.open(NAME, flags, dir_fd=fd)
    try:
        there = os.fstat(file)
        # No name at all is a file that a save replaced just now: still whole.
        if not stat.S_ISREG(there.st_mode) or there.st_nlink > 1:
            raise ValueError("not a plain file of one name")
        if not _owned(there):
            raise ValueError("another account may write it")
        with open(file, "rb", closefd=False) as opened:
            content = opened.read(LIMIT + 1)
    finally:
        os.close(file)
    if len(content) > LIMIT:
        raise ValueError("too large")
    return content, datetime.fromtimestamp(there.st_mtime, UTC)


def _parsed(content):
    """The file's JSON, read as strictly as the updater does
    (``hosttools.jsondata``): UTF-8, each name once, no NaN or infinity, and
    nesting within ``DEPTH``; ``ValueError`` otherwise."""

    def once(pairs):
        """An object's fields."""
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("a field twice")
        return fields

    def refused(name):
        """NaN and the infinities, which JSON does not have."""
        raise ValueError(name)

    def finite(text):
        """A number small enough to hold."""
        value = float(text)
        return value if math.isfinite(value) else refused(text)

    value = json.loads(
        content.decode("utf-8"),
        object_pairs_hook=once,
        parse_constant=refused,
        parse_float=finite,
    )
    level, depth = [value], 0
    while level := [item for item in level if isinstance(item, (dict, list))]:
        depth += 1
        if depth > DEPTH:
            raise ValueError("nested too deeply")
        level = [
            inner
            for item in level
            for inner in (item.values() if isinstance(item, dict) else item)
        ]
    return value


@contextlib.contextmanager
def editing(directory=None):
    """Hold the directory's lock and give an ``Edit``. If the block fails after
    ``Edit.replace``, the old file is put back before the lock is given up. So
    put the database transaction inside: its commit is then part of the block."""
    with contextlib.ExitStack() as stack:
        try:
            fd = stack.enter_context(_opened(directory))
            if not _owned(os.fstat(fd)):
                raise PermissionError("the updater does not trust the directory")
            _lock(fd)
        except OSError as error:
            raise CannotSave("The directory cannot be used.", _why(error)) from error
        # Said outright, for a process forked meanwhile would keep the lock.
        stack.callback(fcntl.flock, fd, fcntl.LOCK_UN)
        edit = Edit(fd)
        try:
            yield edit
        except BaseException:
            edit.undo()
            raise
        edit.tidy()


def _why(error):
    """The ``CannotSave.reason`` for what the server refused."""
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return FULL
    kinds = (PermissionError, FileNotFoundError, NotADirectoryError, IsADirectoryError)
    if isinstance(error, kinds) or error.errno in (errno.EROFS, errno.ELOOP):
        return NOT_READY
    return REFUSED


def _lock(fd):
    """Take the lock on the directory open as ``fd``, waiting ``WAIT`` seconds."""
    until = time.monotonic() + WAIT
    while True:
        try:
            return fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= until:
                raise SaveBusy("Another save is under way.") from None
        time.sleep(0.05)


class Edit:
    """One save under the lock. ``found`` is the file as it was then;
    ``put_back`` is None while nothing was replaced, and after a failure
    whether the file is again what it was."""

    def __init__(self, fd):
        self._fd = fd
        self.found = _found(fd)
        self.put_back = None
        self._ours = None

    def replace(self, settings):
        """Put ``settings`` in the file; call it last in the transaction.

        ``FileChanged`` if somebody wrote the file by hand since ``found``;
        ``CannotSave`` for what the server refuses. Both leave it as it is."""
        found = self.found
        data = _written(checked(settings), found)
        try:
            self.tidy(strict=True)
            self._make(NEW, data)
            if found.state == KNOWN:
                # Written now, so that putting it back needs no space later.
                self._make(OLD, found.content)
            if _found(self._fd).mark != found.mark:
                raise FileChanged("The file was changed meanwhile.")
            if found.state == DAMAGED and _is_directory(self._fd, NAME):
                raise IsADirectoryError(NAME)
            self._ours = _digest(data)
            if found.state == DAMAGED:
                self._rename(NAME, OLD)
            self._rename(NEW, NAME)
            os.fsync(self._fd)
        except OSError as error:
            raise CannotSave("The file cannot be written.", _why(error)) from error

    def undo(self):
        """Put the old file back if ours is there, and remove what is left."""
        if self._ours is not None:
            try:
                self._restore()
                self.put_back = True
            except OSError:
                # ``OLD`` stays, for a person; the caller logs it.
                self.put_back = False
                return
        self.tidy()

    def _restore(self):
        """The old file at its name again, unless somebody wrote there since."""
        now = _found(self._fd)
        if now.mark == self._ours:
            if self.found.state == MISSING:
                os.unlink(NAME, dir_fd=self._fd)
            else:
                self._rename(OLD, NAME)
        elif now.state == MISSING and self.found.state == DAMAGED:
            # Stopped between the two renames.
            self._rename(OLD, NAME)
        elif now.state == DAMAGED and now.mark != self.found.mark:
            # Ours, for all this process can tell: the old one stays beside it.
            raise OSError("the file cannot be read again")
        os.fsync(self._fd)

    def tidy(self, *, strict=False):
        """Remove what this or an earlier save left beside the file."""
        for name in (NEW, OLD):
            try:
                os.unlink(name, dir_fd=self._fd)
            except FileNotFoundError:
                pass
            except OSError:
                # Harmless: the next save tries again.
                if strict:
                    raise

    def _make(self, name, data):
        """Write a new file whole, and to the disk."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        file = os.open(name, flags, 0o600, dir_fd=self._fd)
        try:
            # The updater and a person read it; the umask has no say.
            os.fchmod(file, 0o644)
            with open(file, "wb", closefd=False) as opened:
                opened.write(data)
            os.fsync(file)
        finally:
            os.close(file)

    def _rename(self, old, new):
        """Rename within the directory."""
        os.rename(old, new, src_dir_fd=self._fd, dst_dir_fd=self._fd)


def _written(settings, found):
    """The file's new bytes. Fields that this release does not know, which a
    newer updater may read, stay as they are; ``CannotSave`` if the updater
    would then refuse the file."""
    if found.state == NEWER:
        raise CannotSave("This release does not know the file's form.", NEWER_FORMAT)
    fields = settings.fields()
    if found.state == KNOWN:
        window = found.fields["window"] | fields["window"]
        fields = found.fields | fields | {"window": window}
    try:
        text = json.dumps(fields, indent=2, sort_keys=True) + "\n"
        data = text.encode("ascii")
        if len(data) > LIMIT:
            raise CannotSave("The file would be too large.", TOO_LARGE)
        if settings_of(_parsed(data)) != settings:
            raise ValueError("the updater would refuse it")
    except (ValueError, RecursionError) as error:
        raise CannotSave("The file would not be valid.") from error
    return data
