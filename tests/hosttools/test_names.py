"""The rule for a site's public DNS name (tier L, #3655)."""

import pytest

from parishkit.hosttools import names

LABEL = "a" * 63


@pytest.mark.parametrize(
    "name",
    [
        "example.org",
        "giving.parish.example.org",
        "test.example.org",
        "1-2.xn--p1ai",
        f"{LABEL}.org",
        ".".join([LABEL, LABEL, LABEL, "a" * 57, "org"]),
    ],
)
def test_a_public_name_passes(name):
    assert len(name) <= 253
    assert names.public(name)


@pytest.mark.parametrize(
    "name",
    [
        *("", "example", "localhost", "192.0.2.7", "example.org.", ".example.org"),
        *("a..org", "-a.org", "a-.org", "a_b.org", "Example.org", "a.org\n"),
        *("https://example.org", "example.org/", "exämple.org", "a b.org"),
        f"{LABEL}a.org",
        ".".join([LABEL, LABEL, LABEL, "a" * 58, "org"]),
        *(f"giving.{name}" for name in sorted(names.SPECIAL_USE)),
    ],
)
def test_any_other_name_does_not(name):
    assert not names.public(name)
