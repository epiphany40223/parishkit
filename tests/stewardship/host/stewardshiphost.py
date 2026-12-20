"""Stewardship's fake host: the shared fake host with Stewardship's check
and programs.

The host-tooling spec's Testing (The host boundary). ``StewardshipHost``
is the shared ``fakehost.FakeHost`` given the updater's check of every
call (``programs.check``, as the updater gives the real ``Host`` it) and
the shared fake cosign at the updater's pinned cosign, beside the shared
fake's curl. ``HARNESS_ONLY`` adds its name to the shared fake's.

This module is part of the fake host's harness, held to the structural
rules.
"""

from hosttools.fakecosign import FakeCosign
from hosttools.fakehost import HARNESS_ONLY as SHARED_HARNESS_ONLY
from hosttools.fakehost import FakeHost

from parishkit.stewardship.host import paths, programs

# The shared fake's harness names, and the fake cosign's.
HARNESS_ONLY = SHARED_HARNESS_ONLY | {"cosign"}


class StewardshipHost(FakeHost):
    """The shared fake host with the updater's check and the fake cosign
    (``cosign``) at its pinned cosign's path."""

    def __init__(self, uid=0, call_check=programs.check):
        super().__init__(uid, call_check)
        self.cosign = FakeCosign(
            self.stat, self.place, self.place_dir, self.executed, self.read
        )
        self.programs[str(paths.COSIGN)] = self.cosign
