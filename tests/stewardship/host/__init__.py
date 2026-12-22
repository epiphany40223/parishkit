"""Tests of Stewardship's host tools (docs/specs/host-tooling/spec.md):
its updater and its installer, against the shared fake host, guard and gate."""


def words(text):
    """Return the names in ``text``: a long list of names written as one string."""
    return text.split()
