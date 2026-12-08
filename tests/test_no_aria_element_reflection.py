"""No shipped script reads ARIA element reflection (#2473).

Both products' runs collect this file (SYNC_SHARED_TESTS in
tests/conftest.py, #2864), so it imports nothing either product's
settings lack and needs no database.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Every tree of shipped scripts: Sync's, the shared parishkit.ui static
# directory and Stewardship's. One test covers all three because the rule
# spans products.
TREES = (
    "src/parishkit/sync",
    "src/parishkit/ui/static",
    "src/parishkit/stewardship",
)

# ariaLabelledByElements, ariaActiveDescendantElement and the like.
REFLECTION = re.compile(r"aria[A-Za-z]*Elements?\b")


def test_no_script_reads_aria_element_reflection():
    """The Firefox tests delete these properties from every page (the
    HIDE_ARIA_ELEMENT_REFLECTION workaround in
    tests/stewardship/browser/process_pool.py and
    tests/sync/browser/conftest.py), because Firefox build 1572 crashes
    when a page and Playwright both read them. A script that read them would
    behave differently under test than in a real browser, so fail instead."""
    scripts = [path for tree in TREES for path in (ROOT / tree).rglob("*.js")]
    assert scripts, "found no scripts: the trees moved"
    hits = [
        f"{path.relative_to(ROOT)}: {match.group()}"
        for path in scripts
        for match in REFLECTION.finditer(path.read_text())
    ]
    assert not hits, (
        "Scripts read ARIA element reflection, which the Firefox workaround "
        "HIDE_ARIA_ELEMENT_REFLECTION in tests/stewardship/browser/"
        "process_pool.py and tests/sync/browser/conftest.py deletes from "
        "test pages. Remove the workaround from both files or stop reading "
        f"the property: {hits}"
    )
