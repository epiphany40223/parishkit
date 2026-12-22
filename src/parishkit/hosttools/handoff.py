"""The receiving side of a hand-off between two updaters (HT-R-050,
HT-R-051): the new updater's first checks, before it reads anything
else.

The handing-over updater (slice 11) execs the new one with ``handoff
RUN_ID --locks S,I,D``: the server-wide, intent and deployment locks'
descriptors, which it never released. The new one proves each holds its
lock exclusively (``inherited``, through ``locks.check_inherited``),
then checks that the hand-off record names this run, this process (its
PID and start time, which only an exec keeps), the same descriptors,
itself as the updater taking over, and the target this run installs
(``differences``). The engine then writes ``state.json``'s ``updater``
and removes the record. The sending side is ``engine.Update.hand_over``,
over ``selfupdate``, and a record that a run cut short left is
``engine.Update.recover``'s.
"""

import dataclasses

from . import locks
from .output import shown


@dataclasses.dataclass(frozen=True)
class Handoff:
    """What a handing-over updater passed on (HT-R-050): the three lock
    descriptors (``--locks S,I,D``) and this process's start time (field
    22 of ``/proc/self/stat``, read by the entry point), which the
    hand-off record must name."""

    locks: tuple
    start_time: int


def parse_locks(text):
    """The three descriptors of ``--locks S,I,D``; ``ValueError`` unless
    each is a whole number above standard error's."""
    parts = text.split(",")
    numbers = tuple(int(part) for part in parts if part.isascii() and part.isdigit())
    if len(numbers) != 3 or len(parts) != 3 or min(numbers) < 3:
        raise ValueError(f"--locks takes three descriptors, not {shown(text)}")
    return numbers


def inherited(syscalls, store, handoff, paths):
    """The locks a hand-off passed on, each proved to hold its file of
    ``paths`` (server-wide, intent, deployment) exclusively through its
    own descriptor; ``locks.NotHeld`` names the first that does not."""
    expected = [(fd, path, True) for fd, path in zip(handoff.locks, paths, strict=True)]
    locks.check_inherited(syscalls, store, expected)
    return tuple(locks.Lock(path, fd, True) for fd, path, _ in expected)


def differences(found, run_id, pid, updater, target, handoff):
    """The fields of the hand-off record ``found`` that do not name this
    run: its ID, this process (``pid`` and the start time), the same
    descriptors, ``updater`` as the one taking over, and ``target`` (a
    release's tag) as the release it installs (HT-R-048: the new updater
    installs only the target it was handed). Sorted names, none if it
    is this run's."""
    expected = {"run": run_id, "pid": pid, "to": updater}
    expected |= {"start_time": handoff.start_time, "locks": list(handoff.locks)}
    wrong = [name for name in expected if found.get(name) != expected[name]]
    if found["target"]["release"] != target:
        wrong.append("target")
    return sorted(wrong)
