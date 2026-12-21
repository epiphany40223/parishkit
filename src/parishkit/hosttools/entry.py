"""What every tool's entry point shares: its first act, the real machine
it builds and its holder mode's start.

The structural rules let only an entry point build the real machine (the
real ``Syscalls`` and ``host.Host``) or read the environment, which holder
mode takes as its program's (R-PROC-21). This module does both for every
tool, so a product's entry point names only its own parts: its check of
every call (Sync's ``oneoff.check``), the programs a call may run through
a held descriptor (its ``Layout.held_programs``) and its holder mode's
checks. Each entry point:

1. calls ``start`` before anything opens a file;
2. for arguments starting with ``locks.HOLD``, runs ``holder``, given its
   own ``hold`` (``flow.hold`` over its checks), and returns its status;
3. otherwise builds its run over ``machine``'s host and supervisor.

Nothing here is a decision: tier P runs it, through the tools that use
it, against the real machine.
"""

import os

from .host import Host, report_stream, standard_descriptors
from .supervise import Supervisor
from .syscalls import HELD, REPORT, Syscalls

# The descriptor a lock holder finds its first lock at, the next just
# above (``syscalls.HELD``): what a holder mode's inherited locks name.
FIRST_LOCK = HELD


def start():
    """A tool's first act: standard input, output and error made sure of
    (``host.standard_descriptors``), before anything opens a file."""
    standard_descriptors()


def machine(check, held):
    """The real machine a tool's run is built over: a ``Host`` with the
    product's ``check`` of every call, and its supervisor, over the real
    ``Syscalls``, given ``held``, the programs a call may run through a
    held descriptor; return both, the supervisor not yet prepared (the
    run prepares it)."""
    supervisor = Supervisor(Syscalls(), None, held=held)
    return Host(check, supervisor), supervisor


def environment():
    """The run's environment, read here and only here: what an update run
    execs the new updater with when it hands the run over, unchanged
    (HT-R-050 step 6), and its self-test is given (HT-R-049)."""
    return dict(os.environ)


def holder(arguments, hold, check):
    """Run a tool's holder mode for ``arguments`` through its ``hold``
    (its ``flow.hold``, over its own checks); return its exit status.
    ``hold`` is given the real ``Syscalls``, a durable store over a host
    with the product's ``check``, the environment, read here and only
    here (it is the one the tool built for the held program, R-PROC-21),
    and the tool's standard error at ``syscalls.REPORT`` for the holder's
    own messages."""
    return hold(
        arguments,
        Syscalls(),
        Host(check).durable(),
        dict(os.environ),
        lambda: report_stream(REPORT),
    )
