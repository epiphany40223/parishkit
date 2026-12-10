"""The family's notice and skip link (#2643) in Sync's browser engines.

The checks are the family layer's own (``tests/shared_ui/components.py``),
on a page that belongs to no product and has no shell. Sync's own pages are
checked with the same notice check in ``test_notices_browser.py``.
"""

import pytest
from shared_ui import components

from .conftest import ENGINES

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.mark.parametrize("check", components.CHECKS, ids=lambda check: check.__name__)
def test_shared_components(browser_engine, check):
    """The family's notice and skip link keep their contract."""
    check(browser_engine)


def test_shared_components_have_no_axe_violations(browser_engine, axe_source):
    """Every width and scheme passes Sync's pinned axe-core (UI-A-002)."""
    components.check_no_axe_violations(browser_engine, axe_source)
