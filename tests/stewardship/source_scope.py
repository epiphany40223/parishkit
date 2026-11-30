"""Which source files Stewardship-specific inventories scan (#2207).

Some Stewardship tests scan the whole source tree to pin a Stewardship rule
(who constructs an AdminCaller, which LOCAL branches the local-environment
spec lists, which modules spell a Stewardship design token). Sync is a
separate product that never imports Stewardship, so its code is outside
those rules, and a Sync-only change does not run Stewardship's tests.
Repo-wide rules every product obeys (tests/test_import_boundary.py) keep
scanning Sync instead. tracked_paths lists the checkout for the tests that
pin a rule over every tracked path.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SYNC_TREES = (ROOT / "src" / "parishkit" / "sync", ROOT / "tests" / "sync")


def stewardship_python(directory):
    """Every ``*.py`` under directory except Sync's, sorted."""
    return sorted(
        path
        for path in Path(directory).rglob("*.py")
        if not any(path.resolve().is_relative_to(tree) for tree in SYNC_TREES)
    )


def tracked_paths():
    """Every path git tracks in this checkout; skip where there is none.

    The application image runs these tests without git or a checkout (the
    in-image suite); validate's host runs always have both (an
    actions/checkout clone), so the tests that need it run there. Only
    those two cases skip: any other git failure (such as "dubious
    ownership", or a .git that points at a missing git directory) fails, so
    a broken checkout cannot quietly skip a pin.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    # LC_ALL=C: the skip matches git's own (otherwise localized) message.
    inside = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    # Only a tree with no .git at all is no checkout; a .git file or
    # directory git cannot read is a broken one.
    no_checkout = not (ROOT / ".git").exists()
    if (
        inside.returncode != 0
        and no_checkout
        and "not a git repository" in inside.stderr
    ):
        pytest.skip("not a git checkout")
    assert inside.stdout.strip() == "true", inside.stderr
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split("\0")[:-1]
