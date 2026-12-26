"""Stewardship's own version, which its release tags carry (``stewardship-vX.Y.Z``).

It is the version of the last Stewardship release, which the portal, its
backups and ``pk-stewardship --version`` show. Release Please alone changes
it, in the release pull request (docs/specs/intro/spec.md, "Versioning and
releases"; .github/release-please/), and release.yml, which reads this
file without importing the package, refuses a tag that does not match it.
``pyproject.toml``'s version is the Python distribution's, not this one.
Keep this file a plain assignment: release evidence ignores changes to it.
"""

VERSION = "1.57.0"  # x-release-please-version
