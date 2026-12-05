"""The shared toggletip (#2610, UI-R-005) in Stewardship's browser engines.

The checks are the shared component's own (``tests/shared_ui``); no
Stewardship page loads it yet, and ``ui-v1.js`` keeps its own toggletip
until then.
"""

import pytest
from shared_ui import toggletip

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("check", toggletip.CHECKS, ids=lambda check: check.__name__)
def test_toggletip(browser_engine, check):
    """The shared component keeps its contract."""
    check(browser_engine)


def test_toggletip_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Stewardship's pinned axe-core."""
    toggletip.check_no_axe_violations(browser_engine, axe_source)
