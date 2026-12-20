"""The guard and the collection gate for the shared host modules' tests.

Every test here runs under the tier L and S guard, and the gate decides
what is collected here; ``guard.install_in`` and ``tiers.install_in``
put their hooks in this conftest, scoped to this directory (``guard.py``,
``tiers.py``). Each product's host tests wire the same two for their own
directory in their own conftest.
"""

from . import guard, tiers

guard.install_in(globals(), tiers.HERE)
tiers.install_in(globals(), tiers.HERE)
