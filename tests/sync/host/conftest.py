"""The guard and the collection gate for the host-tooling tests.

Every test here runs under the tier L and S guard, and the gate decides
what is collected here; ``guard.install_in`` and ``tiers.install_in``
put their hooks in this conftest, scoped to this directory (``guard.py``,
``tiers.py``). ``tests/sync/conftest.py``, and the copies of it other
tests make, need nothing of this directory. The process and end-to-end
tests (tiers P and E), when they land in their own directories, are left
alone by the guard.
"""

from . import guard, tiers

guard.install_in(
    globals(), tiers.HERE, [tiers.HERE / directory for directory, _, _ in tiers.GATED]
)
tiers.install_in(globals(), tiers.HERE)
