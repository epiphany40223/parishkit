"""The ``sync`` extra must not drift from the ``stewardship`` extra.

Sync's runtime dependencies (``pyproject.toml``'s ``sync`` extra) repeat the
specifiers that Stewardship already uses for the packages both products
need, so that the versions ``requirements/dev.txt`` pins serve both: Sync's
CI installs that lock, the Sync image's ``requirements/sync.txt`` is
compiled against it (#2209), and Stewardship's image lock pins the shared
packages alike (#2494), so each image runs what was tested. If a
Stewardship bump (say Django ``<5.4``) missed the ``sync`` extra, the
resolver would silently hold the package at the older range. Any change to
``pyproject.toml`` runs the Sync tests, so this catches it.
"""

import re
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def by_name(requirements):
    """Map each requirement's normalized package name to its full text.

    The text is compared whole (whitespace removed), so a difference in
    version range, extras such as ``[socialaccount]`` or environment
    markers all count.
    """
    found = {}
    for requirement in requirements:
        name = re.match(r"[A-Za-z0-9._-]+", requirement).group(0)
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        found[normalized] = re.sub(r"\s+", "", requirement)
    return found


def test_shared_packages_have_identical_specifiers_in_both_extras():
    """Every package listed in both extras has the same specifier in each."""
    extras = tomllib.loads(PYPROJECT.read_text())["project"]["optional-dependencies"]
    sync = by_name(extras["sync"])
    stewardship = by_name(extras["stewardship"])
    drifted = {
        name: (stewardship[name], sync[name])
        for name in sync.keys() & stewardship.keys()
        if sync[name] != stewardship[name]
    }
    assert not drifted, (
        "These packages differ between pyproject.toml's stewardship and sync "
        "extras; update BOTH extras to the same specifier: "
        + "; ".join(
            f"{name}: stewardship {old!r}, sync {new!r}"
            for name, (old, new) in sorted(drifted.items())
        )
    )


def test_sync_repeats_the_packages_it_shares_with_stewardship():
    """The packages Sync needs from Stewardship's list are really shared, so
    the check above has something to compare (a rename would empty it)."""
    extras = tomllib.loads(PYPROJECT.read_text())["project"]["optional-dependencies"]
    shared = by_name(extras["sync"]).keys() & by_name(extras["stewardship"]).keys()
    web = {"django", "django-allauth", "gunicorn", "cryptography", "tzdata"}
    assert web | {"google-auth"} <= shared
