"""The shared sidebar shell (#2627, UI-R-007) in Sync's browser engines.

The checks are the shared shell's own (``tests/shared_ui``), on a page that
belongs to no product; Sync's pages keep their own shell until they adopt
this one (step 2 of #2627). Sync's shell is checked on its pages in
``test_shell_browser.py``.
"""

import pytest
from shared_ui import shell

from .conftest import ENGINES

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.mark.parametrize("check", shell.CHECKS, ids=lambda check: check.__name__)
def test_shared_shell(browser_engine, check):
    """The shared shell keeps its contract."""
    check(browser_engine)


def test_shared_shell_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Sync's pinned axe-core (UI-A-002)."""
    shell.check_no_axe_violations(browser_engine, axe_source)
