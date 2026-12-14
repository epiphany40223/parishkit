"""The shared Help panel (#2616, UI-R-006) in Stewardship's browser engines.

The checks are the shared component's own (``tests/shared_ui``), on its own
page; Stewardship's Admin pages draw it (#3196), as test_page_help.py in
this folder checks in the browser (and tests/stewardship/test_admin_page_help.py
without one).
"""

import pytest
from shared_ui import help_panel

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("check", help_panel.CHECKS, ids=lambda check: check.__name__)
def test_help_panel(browser_engine, check):
    """The shared component keeps its contract."""
    check(browser_engine)


def test_help_panel_has_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Stewardship's pinned axe-core."""
    help_panel.check_no_axe_violations(browser_engine, axe_source)
