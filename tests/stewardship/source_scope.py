"""Which source files Stewardship-specific inventories scan (#2207).

Some Stewardship tests scan the whole source tree to pin a Stewardship rule
(who constructs an AdminCaller, which LOCAL branches the local-environment
spec lists, which modules spell a Stewardship design token). Sync is a
separate product that never imports Stewardship, so its code is outside
those rules, and a Sync-only change does not run Stewardship's tests.
Repo-wide rules every product obeys (tests/test_import_boundary.py) keep
scanning Sync instead.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SYNC_TREES = (ROOT / "src" / "parishkit" / "sync", ROOT / "tests" / "sync")


def stewardship_python(directory):
    """Every ``*.py`` under directory except Sync's, sorted."""
    return sorted(
        path
        for path in Path(directory).rglob("*.py")
        if not any(path.resolve().is_relative_to(tree) for tree in SYNC_TREES)
    )
