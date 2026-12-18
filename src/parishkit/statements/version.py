"""Statements' own version, which its release tags carry (``statements-vX.Y.Z``).

Statements releases on its own schedule, apart from Stewardship and Sync, so
it keeps its own number here. Release Please alone changes it, in the release
pull request (docs/specs/intro/spec.md, "Versioning and releases"). The
Statements workflow reads this file without importing the package and
refuses a ``statements-v*`` tag that does not match it. Keep this file a
plain assignment: release evidence ignores changes to it.
"""

VERSION = "1.0.0"  # x-release-please-version
