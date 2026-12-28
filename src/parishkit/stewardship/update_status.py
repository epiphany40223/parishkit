"""What the server's updater last reported (#3553): Admin Home's updates line,
the two alerts about updates (``jobs.update_health``) and the runs that System
logs keeps (``runs``, ``jobs.update_runs``).

The updater (``parishkit-stewardship-update``, which runs on the server as
root) writes one small JSON file (the host-tooling spec, HT-R-031). Its
directory, which holds nothing else, is mounted read-only into ``web`` and
``worker`` (``runtime_topology``); ``read`` reads the file once for each Home,
once for each System health page and each of its polls, and once a minute for
each of the worker's checks.

The file may come from another release's updater, so ``read`` trusts nothing
about it: not that it is there, a plain file, small, JSON, or of the fields
this release writes. Whatever is wrong is one of the answers, never an
exception, and no text of the file's own gets out: a release is shown only
as a version number, a step only as a plain word, a time only once parsed.

Only the standard library, this release's version and ``update_policy``, which
needs no more at import, are imported here:
``runtime_topology`` and ``service_boundaries`` take ``DIRECTORY`` from here
before Django is set up.
The portal may not import the updater's own code, so the names below repeat
the updater's, and ``tests/stewardship/host/test_status_mount.py`` compares
the two.
"""

import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from . import update_policy
from .version import VERSION

DIRECTORY = Path("/var/lib/parishkit-stewardship/status")
FILE = DIRECTORY / "update-status.json"
# The one form of the file this release knows (HT-R-031).
FORMAT = 1
# The most that is read: far more than the fields of this form take.
LIMIT = 64 * 1024
# How long without a successful check is too long when the updater checks at
# least daily, as it does unless its file says otherwise; and when its policy
# (HT-R-029) has it check once a week, on one of ``WEEKDAYS`` (*Proposed,
# #3641*, ``_allowed``).
STALE = timedelta(days=3)
STALE_WEEKLY = timedelta(days=7) + STALE
EVERY_DAY = "day"
WEEKDAYS = frozenset(
    ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
)
# How far ahead a check, or the time the count starts at, may be: the clocks
# are one server's, so a time beyond this is no time at all, and would hide for
# years that the checks stopped.
AHEAD = timedelta(minutes=10)
# The results that mean the server could not install updates, and may need a
# person. "deferred" (the site was busy) is ordinary, and tried again.
STOPPED = frozenset({"refused", "abandoned", "interrupted"})
# The outcome of the mark that ``--record-running`` leaves on a release that
# ran and that a person went back from (*Proposed, #3835*): no failure.
WENT_BACK = "rolled back from"
# That of a mark on a release whose update failed and was undone by the updater.
UNDONE = "rolled back"
# A stuck update (*Proposed, #3628*; the Administrator's answers 2 and 3 on
# #3622): this many nights in a row put off because the site was busy (the
# updater counts a night once its window has ended), or no answer from the
# busy check that still holds this long after the first. A later check this
# long after counts as the next day's: the updater's window of three hours
# (P-6 of the host-tooling spec) and a clock change can bring a daily check
# that much sooner than a day after the last.
PUT_OFF_NIGHTS = 3
NEXT_DAY = timedelta(hours=20)
# The longest a release may still have to wait for its age (P-4).
LONGEST_WAIT = timedelta(days=update_policy.MOST_DAYS) + AHEAD
NUMBER = r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}"
RELEASE = re.compile(rf"stewardship-v({NUMBER})", re.ASCII)
STEP = re.compile(r"[a-z_]{1,40}", re.ASCII)
# How the updater writes a time.
TIME = "%Y-%m-%dT%H:%M:%SZ"
# What System logs keeps of a run (``Run``, *Proposed, #3214*), by the names its
# audit record has them under: a pattern each, which the database holds too
# (``stewardship_context_action_v1``); a test compares the two.
RUN_FIELDS = {
    "update_from": NUMBER,
    "update_to": NUMBER,
    "update_step": STEP.pattern,
    "update_time": "[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
}
# Where the updater had its settings from (P-9): the portal's file; its own copy
# of the last good one, for a file that is lost or damaged; or its default.
SOURCES = frozenset({"file", "last good copy", "default"})


class Trouble(NamedTuple):
    """What an Administrator should know or do about updates: ``kind`` is
    "held" (an update stopped part-way; nothing goes on until a person acts),
    "stale" (no successful check for ``Updates.allowed``, counted from
    ``Updates.since``, which is its ``at``), "stopped" (the server could not install
    updates when it last looked, ``STOPPED``), "unanswered" (the busy check
    has given no answer since ``at``, and still gave none ``NEXT_DAY``
    later), "put_off" (``PUT_OFF_NIGHTS`` nights or more in a row put off
    because the site was busy), "failed" (an update did not work, and that
    release is not tried again by itself) or "unreadable". ``at`` is when,
    for all but "held", "put_off" and "unreadable"; ``version`` and
    ``step`` are a failed update's, None when the file does not say.
    ``worked`` is True when a "stale" ``at`` is the last check that worked;
    otherwise none is known to have worked since ``at`` (``_since``)."""

    kind: str
    at: datetime | None = None
    version: str | None = None
    step: str | None = None
    worked: bool = False


class RolledBack(NamedTuple):
    """A release that a person went back from (*Proposed, #3835*): when that
    was recorded, and its ``version``, None when the file does not say. It is
    no trouble: the updater installs a newer one, not that one again."""

    at: datetime
    version: str | None = None


class Available(NamedTuple):
    """A release newer than this one that the updater found and has not
    installed (*Proposed, #3214*): its ``version``; when it was first
    ``found``; and until when it is not old enough to install
    (``not_before``), None once it may be. What to say of it is
    ``update_notes.new_version``'s."""

    version: str
    found: datetime
    not_before: datetime | None = None


class Run(NamedTuple):
    """One thing the updater reported that System logs keeps (*Proposed, #3214*):
    its ``kind``, its time ``at``, the versions it went ``before`` and ``after``,
    and the ``step`` it stopped at, each None when the file does not say.
    ``worked`` is when a check last worked, for a run that only says that the
    site is held (``jobs.update_runs``); no record has it. The kinds:

    - "installed": this site's version was installed;
    - "rolled_back": an update failed, and the updater put the version back;
    - "unsettled": one did not finish, and a person must settle it ("held" in
      ``Trouble``; System logs keeps that word for the campaign's hold);
    - "failed": one did not finish, and no more is known;
    - "stopped": a run that was to install one stopped, and the version stayed;
    - "went_back": a person went back from a version (``RolledBack``)."""

    kind: str
    at: datetime
    before: str | None = None
    after: str | None = None
    step: str | None = None
    worked: datetime | None = None

    def fields(self):
        """What its audit record holds (``RUN_FIELDS``). ``strftime`` is not used:
        on Linux it writes a year before 1000 without its zeros, which the record's
        check refuses."""
        time = self.at.replace(tzinfo=None).isoformat(timespec="seconds")
        values = {
            "update_from": self.before,
            "update_to": self.after,
            "update_step": self.step,
            "update_time": f"{time}Z",
        }
        return {name: value for name, value in values.items() if value is not None}


class InUse(NamedTuple):
    """The update settings the updater's last run used (*Proposed, #3214*), for
    the page that sets them: its ``source`` (``SOURCES``) and the ``settings``;
    when it read them (``read_at``); and the window in which an update may next
    start, from ``opens`` to ``closes``, both None while the settings start
    none, or once that window is past. Until ``read_at`` is later than a save,
    the updater has not seen what was saved. ``barred`` is whether the default
    installs nothing, since settings were there and neither they nor a good copy
    could be used (P-9 of the host-tooling spec, *Proposed, #4058*)."""

    source: str
    settings: update_policy.Settings
    read_at: datetime
    opens: datetime | None = None
    closes: datetime | None = None
    barred: bool = False


class Updates(NamedTuple):
    """``state`` is "missing" (no file: automatic updates are not set up),
    "unreadable", "newer" (an updater whose file this release does not know;
    ``version`` is its release, or None) or "known", when the other fields
    say the last check, the last update, whether it was installed (``done``)
    and any ``trouble``, the one Home says. ``troubles`` are all that hold at
    once, ``trouble`` first, for the alerts (``jobs.update_health``).
    ``allowed`` is how long the updater may go without a successful check, or
    None while its policy has checks turned off (``_allowed``): then
    ``checked`` is no check, only when it last ran. ``since`` is when that
    time starts (``_since``, or a later change of how often it checks).
    ``rolled_back`` is the ``RolledBack`` release, if any, ``in_use``
    the settings the updater goes by, None when it does not say
    (``_in_use``), and ``available`` the ``Available`` release, if any."""

    state: str
    version: str | None = None
    checked: datetime | None = None
    updated: datetime | None = None
    done: bool = False
    trouble: Trouble | None = None
    troubles: tuple[Trouble, ...] = ()
    since: datetime | None = None
    allowed: timedelta | None = STALE
    rolled_back: RolledBack | None = None
    in_use: InUse | None = None
    available: Available | None = None


def read(now, path=None):
    """The updater's last report as ``Updates``, at ``now``. Never raises.
    ``path`` is a test's own file."""
    try:
        fields = json.loads(_content(path or FILE))
        return _updates(fields, now)
    except (FileNotFoundError, NotADirectoryError):
        return Updates("missing")
    except (OSError, ValueError, RecursionError):
        return Updates("unreadable", trouble=Trouble("unreadable"))


def runs(now, path=None):
    """What the file tells of at ``now`` that System logs keeps, as ``Run``s,
    oldest first; none for a file that ``read`` could not use. Never raises.

    The file holds the last update, the last check and one mark, so at most
    three. A run that had nothing to install, or was put off, is none."""
    try:
        fields = json.loads(_content(path or FILE))
        found = _updates(fields, now)
    except (OSError, ValueError, RecursionError):
        return ()
    if found.state != "known":
        return ()
    told = [_last_run(fields, found), _stopped_run(fields, found, now)]
    if back := found.rolled_back:
        told.append(Run("went_back", back.at, back.version, VERSION))
    # One dated ahead is from a clock put back: told once that time has come.
    told = [run for run in told if run and run.at - now <= AHEAD]
    return tuple(sorted(told, key=lambda run: run.at))


def _last_run(fields, found):
    """The ``Run`` of the file's last update, or None: for none, or for one that
    says it installed a version that this site does not run."""
    if found.updated is None:
        return None
    update, mark = fields["last_update"], fields.get("failed") or {}
    before, after = (_version(update.get(name)) for name in ("from", "to"))
    if found.done:
        done = Run("installed", found.updated, before, after)
        return done if after == VERSION else None
    kind = "failed"
    if fields["held_for_person"]:
        kind = "unsettled"
    elif mark.get("outcome") == UNDONE and mark.get("release") == update.get("to"):
        kind = "rolled_back"
    return Run(kind, found.updated, before, after, _step(update.get("step")))


def _stopped_run(fields, found, now):
    """The ``Run`` of a last check that was to install and could not, or None.
    One of the last update's own time is that update's run. While the site is
    held, it may be all that tells of an update cut short by a power cut.

    The release it names may be the one that runs: an update that finished, but
    whose record could not be removed. That one was installed, so it is left out."""
    result = fields["last_check"]["result"]
    if result not in STOPPED | {"failed"} or found.checked == found.updated:
        return None
    waiting = fields.get("waiting")
    after = _version(waiting.get("release")) if isinstance(waiting, dict) else None
    after = None if after == VERSION else after
    if not fields["held_for_person"]:
        return Run("stopped", found.checked, after=after)
    since, worked = _since(fields, found.checked, now)
    worked = since if worked else None
    return Run("unsettled", found.checked, after=after, worked=worked)


def _content(path):
    """The file's bytes; ``ValueError`` unless it is a plain file within
    ``LIMIT``. No link is followed, and opening a pipe does not wait."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a plain file")
        with open(fd, "rb", closefd=False) as file:
            content = file.read(LIMIT + 1)
    finally:
        os.close(fd)
    if len(content) > LIMIT:
        raise ValueError("too large")
    return content


def _updates(fields, now):
    """The answer the file's fields give; ``ValueError`` for a field of the
    wrong type or a check in the future, as for a file that is not JSON; but
    ``checks``, ``policy`` or ``available`` in no form is only taken as not
    known (``_allowed``, ``_in_use``, ``_available``). Unknown fields are
    passed over (HT-R-031).

    Home says one trouble, the one that most needs a person. A failed update is
    last: its mark stays until a newer release runs, and its line says that
    only such a one is tried by itself, which must not hide that it cannot be."""
    number = _typed(fields, dict).get("format")
    if _typed(number, int) > FORMAT:
        # Only its release is read, and only if it is there: nothing else of
        # a form this release does not know means anything here.
        updater = fields.get("updater")
        name = updater.get("release") if isinstance(updater, dict) else None
        return Updates("newer", _version(name))
    if number != FORMAT:
        raise ValueError("an unknown format")
    check = _typed(fields.get("last_check"), dict)
    checked, result = _when(check.get("time"), now), _typed(check.get("result"), str)
    since, worked = _since(fields, checked, now)
    allowed, changed = _allowed(fields, now)
    if changed is not None and changed > since:
        # The last check was by the policy before, and may be months old.
        since, worked = changed, False
    held = _typed(fields.get("held_for_person"), bool)
    update = _typed(fields.get("last_update") or {}, dict)
    updated = _time(update.get("time")) if update else None
    mark = _typed(fields.get("failed") or {}, dict)
    failed, rolled_back = _marked(mark)
    troubles = []
    if held:
        # The file does not say which update: the last one it has may be an
        # earlier one, since a run killed outright leaves no report.
        troubles.append(Trouble("held"))
    if allowed is not None and now - since > allowed:
        troubles.append(Trouble("stale", since, worked=worked))
    if result in STOPPED or (result == "failed" and not failed):
        # An update that failed without a mark changed nothing that lasts.
        troubles.append(Trouble("stopped", checked))
    troubles.extend(_stuck(fields, now))
    if failed:
        troubles.append(failed)
    first = troubles[0] if troubles else None
    done = update.get("outcome") == "done"
    found = Updates("known", None, checked, updated, done, first, tuple(troubles))
    return found._replace(
        since=since,
        allowed=allowed,
        rolled_back=rolled_back,
        in_use=_in_use(fields, now),
        available=_available(fields, now),
    )


def _in_use(fields, now):
    """``InUse`` from the file's ``policy``, or None: from an updater before
    #3214, from a run that could not tell them, or in no form this release
    knows. No alert depends on it, so it never makes the file unusable. Its
    ``said`` is the updater's own text, which is not let out."""
    policy = fields.get("policy")
    try:
        source = _typed(policy, dict).get("source")
        if _typed(source, str) not in SOURCES:
            return None
        settings = update_policy.settings_of(policy.get("settings"))
        if settings is None:
            return None
        found = InUse(source, settings, _when(policy.get("read_at"), now))
        if source == "default" and "next" not in policy:
            # Whether it is barred is not told, so nor is whether updates are on.
            return None
        span = policy.get("next")
        if span is None:
            # The default itself always has a next window (HT-R-031).
            return found._replace(barred=source == "default")
        opens, closes = (
            _time(_typed(span, dict).get(name)) for name in ("opens", "closes")
        )
    except ValueError:
        return None
    if opens >= closes:
        return None
    return found._replace(opens=opens, closes=closes) if closes > now else found


def _available(fields, now):
    """``Available`` from the file's ``available``, or None: from an updater
    before #3214, for none, or for a value in no form this release knows,
    which never makes the file unusable, as no alert depends on it.

    Nor is a release told that this site already runs, or an older one: an
    update killed before it wrote the file leaves it there. Nor one no newer
    than the release the updater does not install again by itself (``failed``,
    ``_marked``), or beside such a mark that names none. One whose
    ``not_before`` is past is told only once a run has verified it and found
    that it may be installed; one further ahead than any setting puts it is
    from a clock put back."""
    value, mark = fields.get("available"), fields.get("failed")
    try:
        version = _version(_typed(value, dict).get("release"))
        if version is None or "not_before" not in value:
            return None
        parts, found = _parts(version), _when(value.get("found"), now)
        ready = value["not_before"]
        ready = None if ready is None else _time(ready)
    except ValueError:
        return None
    if version != ".".join(map(str, parts)):
        return None
    passed = [VERSION, *([_version(mark.get("release"))] if mark else [])]
    if any(each is None or parts <= _parts(each) for each in passed):
        return None
    if ready is not None and not now < ready <= now + LONGEST_WAIT:
        return None
    return Available(version, found, ready)


def _allowed(fields, now):
    """How long without a successful check is too long, None with checks
    turned off, and since when the updater checks that often, None if not
    known (*Proposed, #3641*): from the file's ``checks``, whose ``every`` is
    ``EVERY_DAY``, the weekday of a weekly check, or null for off.

    An updater from before then writes none, and one in no form, or since a
    time still to come, is taken as none: ``STALE``, the shortest limit, so
    that no value can hide by mistake that checks stopped."""
    checks = fields.get("checks")
    if not isinstance(checks, dict) or "every" not in checks:
        return STALE, None
    every, since = checks["every"], checks.get("since")
    try:
        since = None if since is None else _when(since, now)
    except ValueError:
        return STALE, None
    if every is None:
        return None, since
    if isinstance(every, str) and every in WEEKDAYS:
        return STALE_WEEKLY, since
    return STALE, since if every == EVERY_DAY else None


def _since(fields, checked, now):
    """When the time allowed starts, given the last check's time, and
    whether a check is known to have worked then: Home names that time as
    the last check that worked, and any other as one since which none has.

    The last check may be one that failed: an updater that runs from a timer
    and cannot check gives each refusal as its last check, whose time alone
    would never grow old. (A run whose policy lets it check nothing leaves
    the last check as it was; but with checks turned off it writes its own,
    which is no check.) It also writes ``last_successful_check``
    (the host-tooling spec, #3574): the time of the last run that fetched
    and verified the release list, or null until one has. While it is null
    the count starts at ``first_written``, when the updater first wrote the
    file, so a server that never manages a check is noticed too. An updater
    from before then writes neither, and the last check is all there is; so
    it is too when ``first_written`` is missing or cannot be used. A
    successful check that cannot be used makes the whole file unusable
    (``ValueError``), as the last check does. Its ``turn`` means nothing
    here."""
    if "last_successful_check" not in fields:
        # An older updater's last check may or may not have worked.
        return checked, False
    succeeded = fields["last_successful_check"]
    if succeeded is not None:
        return _when(_typed(succeeded, dict).get("time"), now), True
    try:
        return _when(fields.get("first_written"), now), False
    except ValueError:
        return checked, False


def _stuck(fields, now):
    """The troubles of an update that cannot go in although nothing failed
    (*Proposed, #3628*): "unanswered", from since when, and when last, its
    busy check gave no answer (``busy_unanswered``), and "put_off", from the
    updater's count of nights in a row put off because the site was busy
    (``put_off``'s ``nights``). "unanswered" comes first: it is what holds
    now, while the count may be days old. Each only once it lasts as its
    alert waits, so Home and the alert say the same.

    An updater before #3628 writes neither field, which is no trouble, and
    a null one is none either. Any other value of the wrong type, ``0`` or
    ``""`` as much as a word, makes the whole file unusable
    (``ValueError``), as any other field does, and so does a time still to
    come (``_when``)."""
    found = []
    unanswered = fields.get("busy_unanswered")
    if unanswered is not None:
        times = _typed(unanswered, dict)
        since, last = (_when(times.get(name), now) for name in ("since", "last"))
        if last - since >= NEXT_DAY:
            found.append(Trouble("unanswered", since))
    put_off = fields.get("put_off")
    if put_off is not None:
        nights = _typed(_typed(put_off, dict).get("nights"), int)
        if nights < 0:
            raise ValueError("a count below none")
        if nights >= PUT_OFF_NIGHTS:
            found.append(Trouble("put_off"))
    return found


def _marked(mark):
    """What the updater's ``mark`` on a release it does not install again by
    itself (HT-R-032) tells of: the "failed" trouble, or the ``RolledBack``
    release, as (trouble, rolled back), None for what it is not.
    The updater keeps the mark until that release itself runs, so one for this
    site's own release or an older one is settled: it says nothing.

    A person's rollback is no failure (*Proposed, #3835*). Any other outcome
    is one, an unknown word too: a failure must never be hidden."""
    if not mark:
        return None, None
    at, version = _time(mark.get("time")), _version(mark.get("release"))
    if version and _parts(version) <= _parts(VERSION):
        return None, None
    if mark.get("outcome") == WENT_BACK:
        return None, RolledBack(at, version)
    step = _step(mark.get("step"))
    return Trouble("failed", at, version, step and step.replace("_", " ")), None


def _step(value):
    """A step's name if it is a plain word (``STEP``), else None."""
    return value if isinstance(value, str) and STEP.fullmatch(value) else None


def _typed(value, kind):
    """``value`` if it is exactly a ``kind`` (True is no whole number)."""
    if type(value) is not kind:
        raise ValueError(f"not {kind.__name__}")
    return value


def _time(value):
    """A time as the updater writes it, in UTC to the second."""
    moment = datetime.strptime(_typed(value, str), TIME)
    return moment.replace(tzinfo=UTC)


def _when(value, now):
    """``_time`` of ``value``, refused (``ValueError``) when it is more than
    ``AHEAD`` after ``now``."""
    moment = _time(value)
    if moment - now > AHEAD:
        raise ValueError("a time in the future")
    return moment


def _version(name):
    """The version number of a release's name, or None for any other text."""
    found = RELEASE.fullmatch(name) if isinstance(name, str) else None
    return found and found[1]


def _parts(version):
    """A version's numbers, to compare."""
    return [int(part) for part in version.split(".")]
