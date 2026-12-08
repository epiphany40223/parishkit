"""The fake host: what the flows get in tests instead of ``host.Host``.

The host-tooling spec's Testing (The host boundary). ``FakeHost`` is the
fake filesystem with its power-cut model (``fakefs``), so ``durable`` is
given the host itself, as it is the real ``Host`` (which subclasses the
real adapter), plus a fake of every other effect ``Host`` has, answering
the same way and deterministically: a monotonic clock, a wall clock,
counted tokens and a user ID. Fake programs arrive with the flows that
first run them. A test checks that it has every public name ``Host`` has,
and that it has no other but the harness's own (``HARNESS_ONLY``), so a
flow cannot come to rely on one the real host lacks without a test
failing.

This module and ``fakefs`` are the fake host's harness: the structural
tests hold them to the package's rules (``structure.HARNESS``), so the
fake reaches nothing of the real machine.
"""

from parishkit.sync.host.durable import Durable

from .fakefs import Clock, FakeFilesystem, Tokens

# The wall clock's start: 2023-11-14T22:13:20Z, a fixed, plain moment.
EPOCH = 1_700_000_000.0

# The fake host's public names that only tests use: how they set up a
# tree, script the fake and look at it. ``Host`` has none of them, and no
# flow may call one.
HARNESS_ONLY = frozenset(
    {
        *("plant", "plant_dir", "plant_fifo", "plant_link", "grow"),
        *("read", "names", "stat", "snapshot", "reboots", "root"),
        *("operations", "operation_names", "failures", "cut", "cut_at", "short"),
        *("locks", "uid", "wall"),
    }
)


class FakeHost(FakeFilesystem):
    """A fake host: ``FakeFilesystem`` and the rest of ``Host``'s effects.

    ``clock`` and ``token`` are a fake ``Clock`` and ``Tokens``, which tests
    may move on or script; ``wall`` is the wall clock, ``uid`` the
    effective user ID ``euid`` answers. A reboot (``reboots``) gives new
    FakeHosts with the same user ID and the wall clock's reading, as a
    real host's wall clock does not go back across a reboot; the
    monotonic clock and the tokens start again.
    """

    def __init__(self, uid=0):
        super().__init__()
        self.clock = Clock()
        self.wall = Clock(EPOCH)
        self.token = Tokens()
        self.uid = uid

    def _booted(self):
        """A reboot's fresh fake host: the same user ID, and the wall clock
        going on from where it was."""
        rebooted = type(self)(uid=self.uid)
        rebooted.wall = Clock(self.wall.now, self.wall.step)
        return rebooted

    def now(self):
        """The fake wall clock's reading."""
        return self.wall()

    def euid(self):
        """The fake effective user ID."""
        return self.uid

    def durable(self):
        """``durable`` over this host, with its tokens and clock."""
        return Durable(self, self.token, self.clock)
