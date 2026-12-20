"""Tests of the shared host modules (src/parishkit/hosttools), with the
fake host, the guard and the gate every product's host tests use
(docs/specs/host-tooling/spec.md)."""


def words(text):
    """Return the names in ``text``: a long list of names written as one string."""
    return text.split()
