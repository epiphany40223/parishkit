"""The shared toggletip (#2610, UI-R-005) in Sync's browser engines.

The checks are the shared component's own (``tests/shared_ui``). Logs and
Audit use it for Search's help (#2517), which ``test_logs_browser.py`` checks.
"""

import pytest
from shared_ui import toggletip

from .conftest import ENGINES

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.mark.parametrize("check", toggletip.CHECKS, ids=lambda check: check.__name__)
def test_toggletip(browser_engine, check):
    """The shared component keeps its contract."""
    check(browser_engine)


def test_toggletip_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Sync's pinned axe-core."""
    toggletip.check_no_axe_violations(browser_engine, axe_source)
