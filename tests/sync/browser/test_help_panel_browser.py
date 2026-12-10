"""The shared Help panel (#2616, UI-R-006) in Sync's browser engines.

The checks are the shared component's own (``tests/shared_ui``); Sync's pages
do not load it.
"""

import pytest
from shared_ui import help_panel

from .conftest import ENGINES

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.mark.parametrize("check", help_panel.CHECKS, ids=lambda check: check.__name__)
def test_help_panel(browser_engine, check):
    """The shared component keeps its contract."""
    check(browser_engine)


def test_help_panel_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Sync's pinned axe-core."""
    help_panel.check_no_axe_violations(browser_engine, axe_source)
