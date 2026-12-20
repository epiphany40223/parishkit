"""The guard and the collection gate for Stewardship's host tests.

Every test here runs under the tier L and S guard, and the gate decides
what is collected here; ``guard.install_in`` and ``tiers.install_in``
put their hooks in this conftest, scoped to this directory (the shared
``tests/hosttools/guard.py``, and ``tiers.py`` over the shared gate).
No directory here is gated yet: Stewardship's process and end-to-end
tests come with the flows that need them.
"""

from hosttools import guard

from . import tiers

guard.install_in(globals(), tiers.HERE)
tiers.install_in(globals(), tiers.HERE)
