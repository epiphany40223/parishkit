"""Lookups: a page asks a service what the entities config refers to are
called (modules spec, Lookups; #2217).

A lookup runs in a thread of the portal, an exception to the rule that the
portal never loads a module's client libraries (the other one is the test
message of Settings > Email, ``parishkit.sync.mail``): the smallest server has
no memory for a process more. So the thread may do little: one bounded
read of names and IDs, never a write to the service, by a function that
``READERS`` names and that is imported when the first lookup needs it.

* ``kinds_for`` says what a page can ask about, and ``start`` asks.
* ``find`` gives a lookup by its ``id``, which a page polls with.

A thread can't be killed. So a lookup is over for the person after
``SECONDS``, whatever its thread does then: a late answer is dropped, a hung
thread doesn't hold up the next lookup, and there are never more than
``THREADS`` of them.

What lookups are out is kept in this process alone, as there is one portal
process. After a restart, a page that waits for one is told that it was
interrupted. A picker's lookup is held for ``HELD`` seconds (``watch``). No
list, no credential and no word of a service's answer reaches the disk or a
log: a thread logs one line of its own, and ``names.saw`` keeps
the names of what config refers to.
"""

import logging
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

from django.db import connections, transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from parishkit.sync import logbook, maintenance
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.secrets import slots

from . import names, references, registry, schema
from .manifest import Manifest

LOGGER = logging.getLogger(__name__)

# The function that reads each kind, by its dotted path, which alone loads a
# client library. It is called with the credential's value, the IDs and the
# ``time.monotonic`` at which the lookup ends, and returns an ``Answer`` or
# raises ``Failed``. One of ParishSoft's gets the kind before these, and the
# organization's number after the credential. A kind without one can't be
# checked yet.
PARISHSOFT = ("ps_ministry", "ps_member_workgroup", "ps_family_workgroup")
READERS = {
    "calendar": "parishkit.sync.modules.google_calendar.read",
    **dict.fromkeys(PARISHSOFT, "parishkit.sync.modules.parishsoft.read"),
}
# The function that reads all there is of a kind, for its picker (``pickers``):
# called as a reader is, but without IDs. A kind without one has no picker.
LISTERS = {
    "calendar": "parishkit.sync.modules.google_calendar.every",
    **dict.fromkeys(PARISHSOFT, "parishkit.sync.modules.parishsoft.every"),
}
# The libraries the readers use, whose log records are kept out (``quiet``).
LIBRARIES = (
    "charset_normalizer",
    "google",
    "parishkit.parishsoft",
    "parishkit.retry",
    "requests",
    "urllib3",
)

SECONDS = 30  # how long a lookup may take, as the person sees it
AGAIN = 30  # seconds from one lookup's start to the next of the same kind
SOON = 3  # the same in a picker, where a person waits to try again
HELD = 300  # seconds that a picker's lookup is held in memory
THREADS = 5  # the most lookup threads alive, hung ones included
KEPT = 50  # how many of Check now's, and of the pickers', are remembered

RUNNING, STORING, DONE, FAILED = "running", "storing", "done", "failed"

CROWDED = "Sync is still waiting for earlier checks. Try again in a minute."
INTERRUPTED = "The check was interrupted. Try again."
UPDATING = "An update started before the answer came. Nothing was changed."
BROKEN = "The check failed because of an error in Sync. Nothing was changed."
NO_ORGANIZATION = "Confirm your parish's ParishSoft organization in Settings first."
CHANGED = (
    "Sync's connection to {where} was changed meanwhile, so this answer wasn't "
    "used. Try again."
)


class Failed(Exception):
    """A lookup that came to nothing. ``words`` tell the person why, in
    Sync's own words: never a service's, which could name a person or hold
    the credential."""

    def __init__(self, words: str):
        super().__init__(words)
        self.words = words


class TimedOut(Failed):
    """A reader found that the lookup's time was over."""

    def __init__(self):
        super().__init__("The lookup's time is over.")


class Refused(Exception):
    """A lookup that isn't started, with the reason for the person."""


@dataclass(frozen=True)
class Answer:
    """What a service said: the names it ``found``, by ID; the IDs it says
    it doesn't have (``gone``); and the IDs it gave no clear answer about
    (``unsure``), which stay as they were. ``whole`` says that ``found`` is
    shown to be all there is, so that what isn't in it is missing."""

    found: dict[int | str, names.Found]
    gone: Collection[int | str] = ()
    unsure: Collection[int | str] = ()
    whole: bool = False


class Source(NamedTuple):
    """What a kind is asked with: the slot that holds the credential, the
    mark of what fills it (``slots.version``), and for ParishSoft's kinds the
    number of the parish's organization. What one source says, another may
    not: nobody joins a lookup of another, nor is its answer used."""

    owner: str
    slot: str
    credential: str
    organization: int | None


def source_of(module: str, kind: str) -> Source:
    """What ``module``'s kind is asked with now."""
    core = references.KINDS[kind].core_slot
    owner = slots.CORE if core else module
    slot = core or registry.get(module).lookups[kind]
    number = organization() if kind in PARISHSOFT else None
    return Source(owner, slot, slots.version(owner, slot), number)


@dataclass(eq=False)
class Lookup:
    """One lookup. Its ``state`` and ``words`` are changed under ``_lock``
    alone. ``words`` are its outcome, as the page's status line says it, and
    ``unsure`` says that the service gave no clear answer about something.

    ``about`` tells apart what is asked of a kind: nothing for Check now,
    else what a picker asks (``pickers``), a typed ID included. Its
    ``answer`` is then held, with the time at which the service was
    ``asked``. All of it goes ``HELD`` seconds after it ``began``."""

    module: str
    kind: str
    source: Source
    about: str = ""
    answer: Answer | None = None
    asked: datetime | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    began: float = field(default_factory=lambda: time.monotonic())
    state: str = RUNNING
    words: str = ""
    unsure: bool = False

    @property
    def ends(self) -> float:
        """When it is over for the person."""
        return self.began + SECONDS

    @property
    def over(self) -> bool:
        """Whether its outcome is known."""
        return self.state in (DONE, FAILED)

    @property
    def where(self) -> str:
        """The service it asks."""
        return references.KINDS[self.kind].where


_lock = threading.Lock()
_lookups: dict[str, Lookup] = {}  # by id, the oldest first
_threads = 0  # alive
_watch: threading.Event | None = None  # ends the thread of ``watch``
_sweeper: threading.Thread | None = None  # that thread, or the last one
_quiet = threading.local()  # ``on`` in a thread whose lookup is out (``quiet``)


def kinds_for(manifest: Manifest, node: schema.Node) -> list[tuple[str, str, str]]:
    """What a page can ask about for records of ``node``: each kind of
    reference with the owner and name of the credential slot it takes."""
    found = []
    for kind in sorted(schema.reference_kinds(node) & READERS.keys()):
        core = references.KINDS[kind].core_slot
        owner = "core" if core else manifest.name
        found.append((kind, owner, core or manifest.lookups[kind]))
    return found


def organization() -> int | None:
    """The number of the parish's organization in ParishSoft, once somebody
    has confirmed it in Settings."""
    numbers = CoreSettings.objects.values_list("parishsoft_organization_id", flat=True)
    return numbers.first()


def start(
    module: str,
    kind: str,
    ids: Iterable[int | str] | None,
    credential: Callable[[], str],
    *,
    about: str = "",
    again: int = AGAIN,
) -> Lookup:
    """Ask the service what ``ids`` are called (``None`` for all it has), and
    return at once.

    One lookup of a module's kind and ``Source``, ``about`` the same, runs at
    a time: a
    second person gets the one that is out, or the one whose answer is still
    held, unless it found nothing: what was missing may be shared by now.
    Raises ``Refused`` when the last one began less than ``again``
    seconds ago, so that nobody can flood a service, or when too
    many threads still wait for an answer. An empty list may be asked for
    again at once: the service did answer. ``credential`` is called only if
    a lookup really starts, as each opening counts as a use; what it raises
    is passed on, and whoever joined meanwhile is told that it can't be used.
    """
    global _threads
    # Before the credential is read: if that is changed in between, the lookup
    # has the older mark and its answer is dropped.
    source = source_of(module, kind)
    with _lock:
        last = latest(module, kind, source, about)
        held = last.answer if last else None  # only one that is done has it
        if last and (not last.over or (held and held.found)):
            return last
        empty = held == Answer({})
        wait = last.began + again - time.monotonic() if last and not empty else 0
        if wait > 0:
            raise Refused(
                f"{last.where} was asked a moment ago. Try again in "
                f"{int(wait) + 1} seconds."
            )
        if _threads >= THREADS:
            raise Refused(CROWDED)
        if about:
            watch()
        lookup = Lookup(module, kind, source, about)
        _lookups[lookup.id] = lookup
        # Counted apart: many typed IDs never push out Check now's.
        like = [
            key for key, each in _lookups.items() if bool(each.about) == bool(about)
        ]
        for key in like[:-KEPT]:
            del _lookups[key]
        _threads += 1
    try:
        value = credential()
    except Exception:
        with _lock:
            _threads -= 1
            # Kept for whoever joined it meanwhile. Nothing was asked, so the
            # next one needn't wait.
            settle(
                lookup,
                FAILED,
                f"The credential for {lookup.where} can't be used now.",
            )
            lookup.began -= AGAIN
        raise
    try:
        begin(lookup, None if ids is None else frozenset(ids), value)
    except RuntimeError:  # no thread can be started
        with _lock:
            _threads -= 1
            settle(lookup, FAILED, BROKEN)
    return lookup


def begin(lookup: Lookup, ids: frozenset | None, credential: str) -> None:
    """Start the thread. A daemon: one that hangs never holds up a stop."""

    def work():
        """Run the lookup, then close the thread's own database connection."""
        try:
            run(lookup, ids, credential)
        finally:
            connections.close_all()

    threading.Thread(target=work, name="sync-lookup", daemon=True).start()


def latest(module: str, kind: str, source: Source, about: str = "") -> Lookup | None:
    """The newest lookup of a module's kind and ``source``, ``about`` the
    same, in its state now. Called with the lock held."""
    wanted = (module, kind, source, about)
    for lookup in reversed(_lookups.values()):
        if (lookup.module, lookup.kind, lookup.source, lookup.about) == wanted:
            expire(lookup)
            return lookup
    return None


def out(module: str, kind: str) -> Lookup | None:
    """The lookup of a module's kind that is out now and can be joined."""
    source = source_of(module, kind)
    with _lock:
        last = latest(module, kind, source)
        return last if last and not last.over else None


def find(module: str, lookup_id: str) -> Lookup | None:
    """A lookup by its ``id``, in its state now, or ``None``: it isn't
    known in this process, or is another module's."""
    with _lock:
        lookup = _lookups.get(lookup_id)
        if lookup is None or lookup.module != module:
            return None
        expire(lookup)
        return lookup


def expire(lookup: Lookup) -> None:
    """End a lookup whose time is over. One whose answer is being stored
    is left to end by itself. Called with the lock held."""
    if lookup.state == RUNNING and time.monotonic() >= lookup.ends:
        settle(
            lookup,
            FAILED,
            f"{lookup.where} didn't answer within {SECONDS} seconds. "
            "Nothing was changed.",
        )


def settle(lookup: Lookup, state: str, words: str = "") -> None:
    """Change a lookup's state. Called with the lock held."""
    lookup.state, lookup.words = state, words


def watch() -> None:
    """See to it that a picker's lookup goes after ``HELD`` seconds, with its
    answer and the ID that was typed: they may name people who are in no
    config. One thread does it for all, and ends with the last of them. One
    that an error ended is replaced. Without it none starts (``Refused``).
    Called with the lock held."""
    global _watch, _sweeper
    if _watch and _sweeper.is_alive():
        return
    stop = threading.Event()

    def work():
        """Let them go, each in its time."""
        while (wait := sweep()) is not None and not stop.wait(wait):
            pass

    thread = threading.Thread(target=work, name="sync-lookup-sweep", daemon=True)
    try:
        thread.start()
    except RuntimeError:  # no thread can be started
        raise Refused(CROWDED) from None
    _watch, _sweeper = stop, thread


def sweep() -> float | None:
    """Let go of the pickers' lookups whose time is over. Returns the seconds
    until the next one's, or ``None`` when none is left."""
    global _watch
    with _lock:
        now = time.monotonic()
        left = []
        for lookup in [each for each in _lookups.values() if each.about]:
            if now >= lookup.began + HELD:
                del _lookups[lookup.id]
            else:
                left.append(lookup.began + HELD - now)
        if not left and _watch:
            _watch.set()
            _watch = None
        return min(left, default=None)


def run(lookup: Lookup, ids: frozenset | None, credential: str) -> None:
    """The thread: ask, then store what was said if it came in time. No
    error leaves it, as its words could name a person."""
    global _threads
    began = time.monotonic()
    try:
        with logbook.context(module=lookup.module):
            outcome = attempt(lookup, ids, credential)
            LOGGER.info(
                "Looked up %s names in %s: %s (%.1f s).",
                references.KINDS[lookup.kind].title.lower(),
                lookup.where,
                outcome,
                time.monotonic() - began,
            )
    finally:
        with _lock:
            _threads -= 1


def heard(record: logging.LogRecord) -> bool:
    """Whether a record may be logged: not a client library's of a lookup."""
    if not getattr(_quiet, "on", False):
        return True
    return not f"{record.name}.".startswith(tuple(f"{each}." for each in LIBRARIES))


@contextmanager
def quiet():
    """Keep what the client libraries log out of this thread's block: an
    address holds an entity's ID, and a warning may quote an answer. Other
    threads' records pass. The root's handlers, which every record of a
    library comes to, are asked (each gets the filter once): a library can
    make a logger at any time, and a filter on one above it isn't asked.

    A handler that is added to the root while the block runs isn't asked, and
    so logs what a library says then. Sync adds none after its start."""
    for handler in logging.getLogger().handlers:
        handler.addFilter(heard)
    _quiet.on = True
    try:
        yield
    finally:
        _quiet.on = False


def attempt(lookup: Lookup, ids: frozenset | None, credential: str) -> str:
    """Ask and store; returns the outcome for the log."""
    asked = timezone.now()
    try:
        read = import_string((LISTERS if ids is None else READERS)[lookup.kind])
        given = [credential] if ids is None else [credential, ids]
        if lookup.kind in PARISHSOFT:
            if lookup.source.organization is None:
                raise Failed(NO_ORGANIZATION)
            given = [
                lookup.kind,
                credential,
                lookup.source.organization,
                *given[1:],
            ]
        with quiet():
            answer = read(*given, lookup.ends)
        with _lock:
            expire(lookup)
            if lookup.over:
                return "answered too late"
            if maintenance.active():
                settle(lookup, FAILED, UPDATING)
                return "dropped for an update"
            settle(lookup, STORING)
        # One transaction, which holds the database's write lock from its start:
        # so the source can't change between the look at it and the storing.
        with transaction.atomic():
            same = source_of(lookup.module, lookup.kind) == lookup.source
            if same:
                names.saw(
                    lookup.kind,
                    answer.found,
                    asked=asked,
                    complete=answer.whole,
                    gone=answer.gone,
                    unsure=answer.unsure,
                )
        if not same:
            with _lock:
                settle(lookup, FAILED, CHANGED.format(where=lookup.where))
            return "dropped, as the connection was changed"
        with _lock:
            lookup.unsure = bool(answer.unsure)
            if lookup.about:
                lookup.answer, lookup.asked = answer, asked
            settle(lookup, DONE, said(lookup, answer))
        return (
            f"{len(answer.found)} found, {len(answer.gone)} not found, "
            f"{len(answer.unsure)} unclear"
        )
    except Failed as error:
        with _lock:
            expire(lookup)
            if not lookup.over:
                settle(lookup, FAILED, error.words)
            return lookup.words
    except Exception as error:
        with _lock:
            expire(lookup)
            if not lookup.over:
                settle(lookup, FAILED, BROKEN)
        return f"failed with {type(error).__name__}"


def said(lookup: Lookup, answer: Answer) -> str:
    """The words for a lookup that was answered."""
    kind = references.KINDS[lookup.kind]
    if count := len(answer.unsure):
        what = kind.called if count == 1 else kind.several
        return f"{lookup.where} gave no clear answer about {count} {what}."
    return f"Checked with {lookup.where}."


def reset() -> None:
    """Forget every lookup (for tests)."""
    global _watch
    with _lock:
        _lookups.clear()
        if _watch:
            _watch.set()
            _watch = None
