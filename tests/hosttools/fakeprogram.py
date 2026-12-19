"""What a fake program's call ends as: an ``Outcome``, and its ``Result``.

The host-tooling spec's Testing (The host boundary): each fake program
(curl's, and each product's own) answers a call with an ``Outcome`` of
its model or a test's, which ``ended`` makes the ``Result`` the real
supervisor would give, or raises what the call would raise.

This module is part of the fake host's harness: the structural tests hold
it to the package's rules, so it reaches nothing of the real machine.
"""

from collections.abc import Callable
from dataclasses import dataclass

from parishkit.hosttools.supervise import Ended, Result


@dataclass
class Outcome:
    """How a call ends: its status and output, or ``timed_out`` (stopped
    at its limit) or ``overflowed`` (stopped for writing more than
    ``supervise.OUTPUT_LIMIT``), or ``raises`` (what its call raises instead of ending:
    an interrupt, a call that could not be watched). For Podman's ``run``,
    ``leaves`` keeps the container after its client ends (the client was
    killed, and conmon keeps the container running), and ``acts``, given
    the container's options and command, does what the container does to
    the host before it ends (writes a backup into a mounted directory),
    through the fake host's harness, as another program would."""

    status: int = 0
    output: bytes = b""
    timed_out: bool = False
    overflowed: bool = False
    raises: BaseException | None = None
    leaves: bool = False
    acts: Callable[[dict, tuple], None] | None = None


def ended(outcome, call):
    """The ``Result`` of a call that ends as ``outcome`` says, or what it
    raises. A terminal call's output went to the terminal: it has none."""
    if outcome.raises is not None:
        raise outcome.raises
    status = outcome.status
    end = Ended(status, 0.0, timed_out=outcome.timed_out, overflowed=outcome.overflowed)
    return Result(end, None if call.terminal else outcome.output)
