"""The update policy and its timing: may this run check for a release, may
it install one, and if not, why and when next (host-tooling spec, Timer
and policy: HT-R-029, P-4, P-6, P-9, P-17, P-21; #3216, #3574).

The timer starts the updater every 15 minutes; this module only decides.
It reads no clock: each caller gives the time (``host.Host.now``'s
seconds since the epoch) and is answered for that moment.

- ``read`` reads the policy file, which the product's account may write,
  as untrusted (P-9): its form is ``problem``'s. A damaged or missing
  file gives the last good copy, or else the default, and says so
  (``Loaded.said``). A damaged file with no good copy installs nothing:
  nobody can tell whether updates were on. ``keep`` keeps the last good
  copy: every timer run, ``--now`` and ``--resume`` call it once they
  hold the product's locks, whatever they then decide; ``--check-host``,
  which may change nothing, never does.
- ``turn`` gives the current or next ``Turn``: the span of time in which
  at most one release is installed, with its identity. It is the window,
  or for the hourly cadence one hour of it.
- ``decide`` answers for a moment; ``last_look``, with the policy read
  again, whether a run it let install may still pass ``barrier_on``; and
  ``too_new`` answers for a release's age.
- ``described`` gives it in a person's words, for ``--check-host``
  (HT-R-036, #3639); ``settings`` and ``opening`` give the status file
  the settings in force and the turn in which an update may next start
  (HT-R-031, #3214).

The window is in local times of a named zone. It opens the first time
that zone's clocks reach the start, and closes the first time after that
they reach the end (``_reach``). So a start in the hour that spring skips
opens when the clocks jump, a window across the hour that autumn repeats
is an hour longer, and one wholly inside a skipped hour does not open.
"""

import dataclasses
import datetime
import hashlib
import re
import stat
import zoneinfo

from . import jsondata, records
from .durable import OTHERS_WRITE, Untrusted, unopened_file
from .layout import product_dirs
from .output import reason, shown

# The file's form; a changed meaning takes a new number (HT-R-031).
FORMAT = 1
# The most the file may hold: ten times what its form needs.
LIMIT = 4096
NAME = "update-policy.json"
HOURLY, DAILY, WEEKLY = CADENCES = ("hourly", "daily", "weekly")
# In the order of ``date.weekday``.
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
# What ``Loaded.every`` says of a policy that checks at least daily.
EVERY_DAY = "day"
MOST_DAYS = 30
# The longest name of a time zone that is looked up: three times the
# longest there is. ``zoneinfo`` imports a package for each part of a name
# it has no file for, so a very long one ends in a ``RecursionError``.
LONGEST_ZONE = 100
# How many of the fields not known here the log names; it counts the rest,
# since the file's writer could else fill the log with them.
NAMED = 5
# The fields the form has (``campaign_hold`` where the product has one).
FIELDS = ("format", "check", "install", "cadence", "weekday", "deferral_days", "window")
WINDOW_FIELDS = ("start", "end", "time_zone")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
MINUTE = datetime.timedelta(minutes=1)
HOUR = datetime.timedelta(hours=1)
DAY = datetime.timedelta(days=1)
# The shortest window, in minutes. A server's turn begins within the
# window's first half, so an hour leaves the 15-minute timer two firings.
SHORTEST = 60
# Where a policy came from (``Loaded.source``).
FILE, COPY, DEFAULT = "file", "last good copy", "default"
NO_ZONES = (
    "this server has no time zone database, so the update window cannot be "
    "told: install the tzdata package"
)


@dataclasses.dataclass(frozen=True)
class Place:
    """A product's policy file: its ``path``; the ``owners`` its directory
    and it may have (root, and the product's account once its portal
    writes it); and whether the product has a campaign hold (P-17).

    Each of the two may have either owner, whichever the other has: a file
    root wrote by hand stays valid in the directory given to the portal,
    until the portal's first save replaces it, and the account that may
    write one of them gains nothing by the other being root's."""

    path: object
    owners: tuple = (0,)
    campaigns: bool = False


@dataclasses.dataclass(frozen=True)
class Policy:
    """What the Administrator chose (HT-R-029). ``weekday`` is
    ``date.weekday``'s number, or None; ``start`` and ``end`` are local
    times in ``zone``, whose name is ``time_zone``."""

    check: bool
    install: bool
    cadence: str
    weekday: object
    start: datetime.time
    end: datetime.time
    time_zone: str
    zone: object
    deferral_days: int
    campaign_hold: bool


@dataclasses.dataclass(frozen=True)
class Loaded:
    """The policy in force: ``policy`` (None when no window can be told),
    its ``source``, what the log, the status file and ``--check-host``
    must say about it (``said``, or None), whether the file or its copy
    was ``damaged``, and, when the file was good, the ``fields`` of it
    this updater knows, which ``keep`` keeps."""

    policy: object
    source: object
    said: object = None
    damaged: bool = False
    fields: object = None

    @property
    def barred(self):
        """Why the policy lets no release be installed at any time, or
        None."""
        if self.policy is None or (self.source == DEFAULT and self.damaged):
            return self.said
        if not self.policy.install:
            return "installing updates automatically is off"
        if self.policy.campaign_hold:
            return "the campaign hold is on, and it holds every release"
        return None

    @property
    def every(self):
        """How often the timer checks at least (*Proposed, #3641*): ``EVERY_DAY``,
        for the hourly cadence too; a weekday's name for the weekly one, but
        only while releases may be installed, since a policy that installs
        none checks daily whatever its cadence (``turn``); or None with
        checking off. Not to be asked while ``policy`` is None."""
        if not self.policy.check:
            return None
        weekly = self.policy.cadence == WEEKLY and self.barred is None
        return WEEKDAYS[self.policy.weekday] if weekly else EVERY_DAY


@dataclasses.dataclass(frozen=True)
class Turn:
    """A span of time in which at most one release is installed, from
    ``opens`` until just before ``closes`` (UTC). ``identity`` is the
    local date its window opened for or, for the hourly cadence, the
    local time its hour opens at with the zone's offset then
    (``2026-01-15T03:00-05:00``), so that moving the window's start by
    whole hours names the hour as before. Compare it only for equality,
    since a clock put right may go back. ``night`` is the local date its
    window opened for, which is the identity but for the hourly cadence:
    the night that the count of nights put off counts (*Proposed, #3628*,
    ``engine.Update.nights_put_off``), so that one busy window is one
    night whatever the cadence. It takes no part in comparing turns."""

    identity: str
    opens: datetime.datetime
    closes: datetime.datetime
    night: str = dataclasses.field(default="", compare=False)

    @property
    def window(self):
        """The night of this turn's window: ``night``, or the identity."""
        return self.night or self.identity

    def holds(self, now):
        """Whether ``now`` is inside it. The second look before
        ``barrier_on`` is ``last_look``, which reads the policy again;
        this alone would miss a hold turned on meanwhile."""
        return self.opens <= _moment(now) < self.closes

    def begins(self, install_id):
        """When this server's part of it begins (the jitter): a whole
        minute in its first half, always the same for one ``install_id``;
        its opening for an ID of None."""
        if install_id is None:
            return self.opens
        minutes = max((self.closes - self.opens) // (2 * MINUTE), 1)
        digest = hashlib.sha256(install_id.encode("utf-8")).digest()
        return self.opens + int.from_bytes(digest) % minutes * MINUTE


@dataclasses.dataclass(frozen=True)
class Decision:
    """Whether a run may ``check`` and ``install``; ``why`` not, for a
    person (None when it may do both); the ``turn`` it is for; and when a
    run may ``next`` do more, or None when no time tells (a person, or
    the clock's synchronization, must come first)."""

    check: bool
    install: bool
    why: object = None
    turn: object = None
    next: object = None


def place(product, owners=(0,), campaigns=False):
    """``product``'s policy file in its configuration directory, in a
    directory of its own, the one its portal's container mounts."""
    return Place(product_dirs(product)[1] / "policy" / NAME, owners, campaigns)


def problem(fields, campaigns):
    """What is wrong with the file's fields, or None. Every field but
    ``weekday`` is required, so a misspelt name is never taken for a
    choice left out; one this updater does not know is passed over
    (HT-R-031). ``weekday`` is a day's name with the weekly cadence; with
    another it may be left out or null, as a portal that always writes it
    may, but one given is still a day's name."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if type(fields.get("format")) is not int or fields["format"] != FORMAT:
        return f"format is not {FORMAT}"
    for name in ("check", "install", *(("campaign_hold",) if campaigns else ())):
        if not isinstance(fields.get(name), bool):
            return f"{name} is not true or false"
    if fields.get("cadence") not in CADENCES:
        return "cadence is not one of " + ", ".join(CADENCES)
    weekday = fields.get("weekday")
    if weekday not in WEEKDAYS and (fields["cadence"] == WEEKLY or weekday is not None):
        return "weekday is not one of " + ", ".join(WEEKDAYS)
    days = fields.get("deferral_days")
    if type(days) is not int or not 0 <= days <= MOST_DAYS:
        return f"deferral_days is not a whole number from 0 to {MOST_DAYS}"
    return _window_problem(fields.get("window"))


def _checked(where):
    """The check that ``read`` and ``keep`` give a policy's fields, the
    file's and the last good copy's: ``problem``'s, and that this module can
    make of them all that ``read`` does.

    The file's writer chooses its content, and every run reads it before it
    settles even a change cut short, so nothing in it may end a run: any
    error it causes here, of whatever kind, makes the file damaged, and the
    last good copy or the default is used (P-9). So every ``Exception`` is
    caught, not a list of those foreseen. That hides nothing else: this only
    computes, and looks a time zone up; it runs no program, so no
    ``Interrupted`` can come from it, and what reads the file is outside."""

    def checked(fields):
        try:
            found = problem(fields, where.campaigns)
            if found is None:
                _policy(fields, where), _known(fields, where), _unknown(fields, where)
            return found
        except Exception as error:
            return f"its settings cannot be read ({type(error).__name__})"

    return checked


def _window_problem(window):
    """What is wrong with the file's ``window``, or None."""
    if not isinstance(window, dict):
        return "window is not a JSON object"
    for name in ("start", "end"):
        value = window.get(name)
        if not isinstance(value, str) or not CLOCK.fullmatch(value):
            return f"window's {name} is not a time from 00:00 to 23:59"
    start, end = (_minutes(_clock(window[name])) for name in ("start", "end"))
    if 0 < (end - start) % (24 * 60) < SHORTEST:
        return f"window is shorter than {SHORTEST} minutes"
    name = window.get("time_zone")
    if not isinstance(name, str) or _zone(name) is None:
        return f"window's time_zone {shown(name)} names no time zone of this server"
    return None


def read(store, where, files, host_zone=None):
    """The policy in force (``Loaded``), from the file at ``where`` (a
    ``Place``), its last good copy in ``files`` (``layout.StateFiles``)
    or the default, in ``host_zone``, the name of the server's own zone.
    It writes nothing."""
    if _zone("UTC") is None:
        return Loaded(None, None, NO_ZONES, True)

    checked = _checked(where)
    try:
        fields = jsondata.parsed(_content(store, where), checked)
    except FileNotFoundError:
        damaged, missing, why = False, True, f"there is no {where.path}"
    except ValueError as error:
        damaged, missing, why = True, False, f"{where.path} cannot be used: {error}"
    else:
        said = _unknown(fields, where)
        return Loaded(_policy(fields, where), FILE, said, False, _known(fields, where))
    try:
        kept = records.load(store, files.policy, checked)
    except FileNotFoundError:
        pass
    except ValueError as error:
        damaged = True
        why += f"; its last good copy {files.policy} cannot be used either: {error}"
    else:
        why += "; its last good copy is used"
        return Loaded(_policy(kept, where), COPY, why, damaged)
    why += "; the default policy is used"
    if damaged:
        right = "written again" if missing else "put right"
        why += f", and nothing is installed until the file is {right}"
    return Loaded(_default(host_zone, where), DEFAULT, why, damaged)


def described(loaded, where, timer):
    """The policy in force as ``--check-host`` prints it (HT-R-036, #3639),
    in lines for a person who may never have seen the file: what is wrong
    with it and what to do, what the policy allows, and each setting.
    What it allows is not what will happen: the check does not look at
    whether the updater's timer (the unit ``timer``) is on, and a check
    that refused may stop an update too.

    The file is untrusted: its zone's name is escaped here (``shown``), and
    every name of its in ``Loaded.said`` already is (each bounded, in a
    file of at most ``LIMIT`` bytes); the rest is this module's own words."""
    policy = loaded.policy
    default = loaded.source == DEFAULT
    source = f" (from {where.path})" if loaded.source == FILE else ""
    lines = [f"Update policy{source}:"]
    said = f"{loaded.said[0].upper()}{loaded.said[1:]}." if loaded.said else None
    if default and not loaded.damaged:
        # How every server starts: nothing is wrong.
        lines.append(f"{said} To choose other settings, write that file.")
    elif said:
        lines.append(f"warning: {said}")
    if policy is None:
        lines.append(
            "Until then, updates do not install by themselves and no new "
            "release is looked for."
        )
        return lines
    if loaded.source == COPY or (default and loaded.damaged):
        lines.append(
            "To fix this, correct the policy file (or write it again if it is "
            "missing), then run this check again."
        )
    on_off = {True: "on", False: "off"}
    installs = on_off[policy.install]
    looks = "the updater's timer may only look for a new release, once a day."
    if not policy.check:
        # ``barred`` leaves this to ``decide``, which asks it first.
        lines.append(
            "Updates do not install by themselves: checking for new releases is off."
        )
    elif loaded.barred is None:
        lines.append(
            "This policy lets updates install by themselves while the updater's "
            f"timer is on. To see whether it is on, run: systemctl is-enabled {timer}"
        )
    elif default:
        # The default bars only for a damaged file, just warned of.
        installs = "off, because of the warning above"
        lines.append(f"Until then, {looks}")
    else:
        lines.append(
            f"Updates do not install by themselves: {loaded.barred}. For now, {looks}"
        )
    often = {HOURLY: "an hour", DAILY: "a day", WEEKLY: "a week"}[policy.cadence]
    if policy.cadence == WEEKLY:
        often += f", on {WEEKDAYS[policy.weekday].capitalize()}"
    next_day = " the next day" if policy.end <= policy.start else ""
    zone = shown(policy.time_zone)
    if default and zone == "UTC":
        zone += ", also used when the server's own cannot be told"
    wait = f"{policy.deferral_days} day{'' if policy.deferral_days == 1 else 's'}"
    if policy.deferral_days:
        wait += ", or none if the running release is withdrawn"
    lines += [
        f"  Check for new releases: {on_off[policy.check]}",
        f"  Install updates automatically: {installs}",
        f"  Install how often: at most once {often}",
        f"  Start installing between: {policy.start:%H:%M} and "
        f"{policy.end:%H:%M}{next_day} (time zone {zone})",
        f"  Wait after a release is published: {wait}",
    ]
    if where.campaigns:
        lines.append(f"  Campaign hold: {on_off[policy.campaign_hold]}")
    return lines


def keep(store, where, files, loaded):
    """Keep the policy ``read`` took from the file as its last good copy,
    unless that is what the copy holds; return whether it was written.

    Only the fields this updater knows are written and compared
    (``Loaded.fields``): one it passes over is no use to it, and could
    make the copy larger than any file the tools write. Call it holding
    the product's locks (HT-R-018), as every timer run, ``--now`` and
    ``--resume`` do, so two runs never write it at once. ``store.write``'s
    failures (``OSError``, ``FileNotFoundError`` for a missing state
    directory, ``durable.NotFlushed``) reach the caller, which logs them
    and goes on: the copy is a fallback, and the next good read writes it
    again.
    """
    if loaded.fields is None:
        return False

    checked = _checked(where)
    try:
        if records.load(store, files.policy, checked) == loaded.fields:
            return False
    except (FileNotFoundError, ValueError):
        pass
    store.write(files.policy, records.dumped(loaded.fields, checked))
    return True


def turn(loaded, now):
    """The ``Turn`` that ``now`` is in, or else the next one. A policy
    that installs nothing has a turn a day, whatever its cadence, since
    it checks once a day (P-21)."""
    policy, moment = loaded.policy, _moment(now)
    cadence = policy.cadence if loaded.barred is None else DAILY
    # The first window that has not closed, from yesterday's on: no window
    # lasts longer than a day.
    day = moment.astimezone(policy.zone).date() - DAY
    while True:
        opens = _reach(policy.zone, day, policy.start)
        last = day + DAY if policy.end <= policy.start else day
        closes = _reach(policy.zone, last, policy.end)
        due = cadence != WEEKLY or day.weekday() == policy.weekday
        if due and max(opens, moment) < closes:
            break
        day += DAY
    if cadence != HOURLY:
        return Turn(day.isoformat(), opens, closes)
    opens += (max(opens, moment) - opens) // HOUR * HOUR
    # Named by the local time it opens at, with the offset, which tells
    # the two readings of a repeated hour apart.
    identity = opens.astimezone(policy.zone).isoformat(timespec="minutes")
    return Turn(identity, opens, min(opens + HOUR, closes), day.isoformat())


def decide(loaded, now, *, synchronized, install_id=None, checked=None, used=()):
    """What a timer run at ``now`` may do (``Decision``).

    ``synchronized`` is whether systemd calls the server's clock
    synchronized (``platforms.clock`` asks it): by a clock that may be
    wrong, by a minute or by years, nothing is decided. ``checked`` is
    the identity of the turn in which a check last succeeded, or None if
    there was none. ``used`` holds the identities of the turns in which
    a change last started and was not merely deferred, as each record of
    it says (the status file's and ``state.json``'s, #3574), None for a
    record that names none: the turn is used if any of them is its own.
    """
    policy = loaded.policy
    if policy is None:
        return Decision(False, False, loaded.said)
    if not policy.check:
        return Decision(False, False, "checking for new releases is off")
    if not synchronized:
        why = "the server's clock is not synchronized, so the time cannot be trusted"
        return Decision(False, False, why)
    current = turn(loaded, now)
    begins = current.begins(install_id)
    if _moment(now) < begins:
        why = "the update window is closed; this server's next turn begins"
        if current.holds(now):
            why = "the update window is open, but this server's turn in it begins"
        why += f" at {_said(policy, begins)}"
        return Decision(False, False, why, current, begins)
    after = turn(loaded, current.closes.timestamp()).begins(install_id)
    if loaded.barred is None:
        if current.identity not in used:
            return Decision(True, True, None, current)
        why = "an update already ran in this turn"
    elif checked != current.identity:
        return Decision(True, False, loaded.barred, current)
    else:
        why = f"today's check is done, and {loaded.barred}"
    why += f"; the next turn begins at {_said(policy, after)}"
    return Decision(False, False, why, current, after)


def opening(loaded, now, used=()):
    """The ``Turn`` in which an update may next start, for the status file
    (*Proposed, #3214*): the one ``now`` is in or the next, but none that is
    ``used`` (``decide``'s). None while the policy starts none: checking or
    installing off, held, or barred by a damaged file. A release's age, this
    server's jitter and a busy site may each still put an update off to
    later in the turn, or to a later one."""
    if loaded.policy is None or not loaded.policy.check or loaded.barred is not None:
        return None
    found = turn(loaded, now)
    while found.identity in used:
        found = turn(loaded, found.closes.timestamp())
    return found


def last_look(first, loaded, now, **given):
    """Why a run that ``decide`` let install (``first``) may not pass
    ``barrier_on`` at ``now``, or None: the second look, just before it.

    ``loaded`` is the policy ``read`` again for this look, and ``given``
    are ``decide``'s keywords, as for ``first``. The run goes on only if
    ``decide`` still lets it install, and in the same turn. So a hold, or
    installing or checking turned off while the run prepared (which can
    take an hour), stops it there (P-17, P-21), as does its turn ending.
    """
    again = decide(loaded, now, **given)
    if not again.install:
        return again.why
    if again.turn.identity != first.turn.identity:
        return f"the turn this run began in, {first.turn.identity}, has ended"
    return None


def too_new(policy, published, now, withdrawn=False):
    """Why a release ``published`` then (an aware ``datetime``) may not be
    installed at ``now`` because of its age (P-4), or None. While the
    running release is ``withdrawn``, there is no deferral: P-5 moves to
    the next newer release as soon as it is published. One published
    after ``now`` is refused whatever the deferral: the clock is slow."""
    moment, ready = _moment(now), old_enough(policy, published, withdrawn)
    if moment < published:
        return "it was published later than this server's clock says it is now"
    if moment < ready:
        days = policy.deferral_days
        return f"it is not yet {days} days old; it will be at {_said(policy, ready)}"
    return None


def old_enough(policy, published, withdrawn=False):
    """From when a release ``published`` then may be installed, as far as its
    age goes (``too_new``)."""
    return published if withdrawn else published + policy.deferral_days * DAY


def _reach(zone, day, clock):
    """The first moment (UTC) at which ``zone``'s clocks read ``clock`` on
    ``day`` or later: the first of two when that time comes twice, and
    the jump itself when the clocks skip it."""
    wanted = datetime.datetime.combine(day, clock)
    first, second = (
        wanted.replace(tzinfo=zone, fold=fold).astimezone(datetime.UTC)
        for fold in (0, 1)
    )
    if first <= second:
        return first
    # Skipped: ``second`` is before the jump and ``first`` after it.
    while second.astimezone(zone).replace(tzinfo=None) < wanted:
        second += MINUTE
    return second


def _content(store, where):
    """The policy file's bytes, read as R-OTH-11 says: its directory's
    parent walked to from ``/``, then the directory and the file each
    opened in the one before, no link followed, and its owner and mode
    checked through its descriptor. ``FileNotFoundError`` if any of them
    is not there, ``ValueError`` for what is wrong."""
    directory = where.path.parent
    held = []
    try:
        held.append(store.open_trusted(directory.parent))
        held.append(store.open_dir_at(held[-1], directory.name))
        _owned(store.fstat(held[-1]), where.owners, f"its directory {directory}")
        held.append(store.open_read_at(held[-1], where.path.name))
        found = store.fstat(held[-1])
        _owned(found, where.owners, "it")
        # None left is a file the portal's save replaced once it was opened
        # here: still whole, and with no name for anyone to reach it by.
        if found.st_nlink > 1:
            raise ValueError("it has another name too")
        data = store.read_capped(held[-1], LIMIT)
    except Untrusted as error:
        if error.missing:
            raise FileNotFoundError(str(error)) from None
        raise ValueError(str(error)) from None
    except FileNotFoundError:
        raise
    except OSError as error:
        if len(held) == 1:
            why = f"its directory {directory} {unopened_file(error)}"
        elif len(held) == 2:
            why = f"it {unopened_file(error)}"
        else:
            why = f"it cannot be read ({reason(error)})"
        raise ValueError(why) from None
    finally:
        for fd in held:
            store.close(fd)
    if len(data) > LIMIT:
        raise ValueError(f"it holds more than {LIMIT} bytes")
    if not data:
        raise ValueError("it is empty")
    return data


def _owned(found, owners, what):
    """Refuse (``ValueError``) ``what`` unless one of ``owners`` has it
    and neither its group nor others may write to it, in the words of
    ``durable``'s trusted walk."""
    if found.st_uid not in owners:
        allowed = " or ".join("root" if uid == 0 else f"user {uid}" for uid in owners)
        raise ValueError(f"{what} belongs to user {found.st_uid}, not {allowed}")
    if found.st_mode & OTHERS_WRITE:
        mode = stat.S_IMODE(found.st_mode)
        raise ValueError(
            f"{what} is writable by others than its owner (mode {mode:04o})"
        )


def _policy(fields, where):
    """The ``Policy`` of a file's checked fields; no campaign hold for a
    product that has none, whatever the file says."""
    window, weekday = fields["window"], fields.get("weekday")
    return Policy(
        check=fields["check"],
        install=fields["install"],
        cadence=fields["cadence"],
        weekday=None if weekday is None else WEEKDAYS.index(weekday),
        start=_clock(window["start"]),
        end=_clock(window["end"]),
        time_zone=window["time_zone"],
        zone=_zone(window["time_zone"]),
        deferral_days=fields["deferral_days"],
        campaign_hold=where.campaigns and fields["campaign_hold"],
    )


def settings(loaded, where):
    """The policy in force as fields of the policy file's own form, for the
    status file (*Proposed, #3214*), or None when no policy can be used:
    every field this updater knows, whatever the policy's source, so that
    the portal can compare them with the file's. ``weekday`` is null where
    the file names none; ``campaign_hold`` is there where the product has
    one."""
    chosen = loaded.policy
    if chosen is None:
        return None
    window = {
        "start": f"{chosen.start:%H:%M}",
        "end": f"{chosen.end:%H:%M}",
        "time_zone": chosen.time_zone,
    }
    fields = {
        "format": FORMAT,
        "check": chosen.check,
        "install": chosen.install,
        "cadence": chosen.cadence,
        "weekday": None if chosen.weekday is None else WEEKDAYS[chosen.weekday],
        "deferral_days": chosen.deferral_days,
        "window": window,
    }
    if where.campaigns:
        fields["campaign_hold"] = chosen.campaign_hold
    return fields


def _default(host_zone, where):
    """The policy of an Administrator who chose nothing: 02:00 to 05:00
    every day in the server's zone, or UTC when that names none (P-6)."""
    name = host_zone if host_zone and _zone(host_zone) is not None else "UTC"
    window = {"start": "02:00", "end": "05:00", "time_zone": name}
    chosen = {"check": True, "install": True, "cadence": DAILY, "deferral_days": 2}
    return _policy({**chosen, "window": window, "campaign_hold": False}, where)


def _names(where):
    """The names of the fields this updater knows in ``where``'s file."""
    return (*FIELDS, *(("campaign_hold",) if where.campaigns else ()))


def _known(fields, where):
    """A checked file's fields that this updater knows, its window's
    included, and no others: what the last good copy keeps."""
    window = {name: fields["window"][name] for name in WINDOW_FIELDS}
    known = {name: fields[name] for name in _names(where) if name in fields}
    return known | {"window": window}


def _unknown(fields, where):
    """What to say of the fields this updater does not know, its
    window's named as ``window.NAME``, or None: the first ``NAMED`` by
    name, and how many more."""
    names = sorted(set(fields) - set(_names(where)))
    names += sorted(
        f"window.{name}" for name in set(fields["window"]) - {*WINDOW_FIELDS}
    )
    if not names:
        return None
    said = ", ".join(map(shown, names[:NAMED]))
    if len(names) > NAMED:
        said += f" and {len(names) - NAMED} more"
    return f"{where.path} has fields not known here, passed over: {said}"


def _zone(name):
    """The time zone ``name``, or None when this server's database has
    none of that name, or it is longer than ``LONGEST_ZONE``."""
    if len(name) > LONGEST_ZONE:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError, RecursionError):
        return None


def _clock(text):
    """A checked ``HH:MM`` as a time of day."""
    return datetime.time.fromisoformat(text)


def _minutes(clock):
    """A time of day in minutes after midnight."""
    return clock.hour * 60 + clock.minute


def _moment(now):
    """Seconds since the epoch as an aware UTC ``datetime``."""
    return datetime.datetime.fromtimestamp(now, datetime.UTC)


def _said(policy, moment):
    """A moment as a person in the policy's zone reads it; the zone's
    abbreviation tells the two readings of a repeated hour apart."""
    local = moment.astimezone(policy.zone)
    return f"{local:%Y-%m-%d %H:%M %Z} ({policy.time_zone})"
