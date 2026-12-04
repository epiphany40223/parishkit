"""The shared sidebar shell (#2627, UI-R-007) in Stewardship's browser engines.

The checks are the shared shell's own (``tests/shared_ui``), on a page that
belongs to no product. Stewardship's Admin base loads it since step 3 of
#2627; browser/test_admin_shell.py checks it there.
"""

import pytest
from shared_ui import shell

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("check", shell.CHECKS, ids=lambda check: check.__name__)
def test_shared_shell(browser_engine, check):
    """The shared shell keeps its contract."""
    check(browser_engine)


def test_shared_shell_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Stewardship's pinned axe-core (UI-A-002)."""
    shell.check_no_axe_violations(browser_engine, axe_source)
