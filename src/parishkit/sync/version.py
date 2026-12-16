"""Sync's own version, which its release tags carry (``sync-vX.Y.Z``).

Sync releases on its own schedule, apart from Stewardship
(``parishkit/stewardship/version.py``), so it keeps its own number here.
Release Please alone changes it, in the release pull request
(docs/specs/intro/spec.md, "Versioning and releases"). The release workflow
reads this file without importing the package and refuses a ``sync-v*`` tag
that does not match it (see the deployment spec's Release and image). Keep
this file a plain assignment: release evidence ignores changes to it.
"""

VERSION = "0.1.0"  # x-release-please-version
