"""Sync's own version, which its release tags carry (``sync-vX.Y.Z``).

The ``parishkit`` distribution's version in ``pyproject.toml`` is
Stewardship's; Sync releases on its own schedule, so it keeps its own number
here. The release workflow reads this file without importing the package and
refuses a ``sync-v*`` tag that does not match it (see the deployment spec's
Release and image). Bump it in the pull request that prepares a release.
"""

VERSION = "0.1.0"
