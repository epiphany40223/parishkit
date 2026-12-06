"""The converted Reports pages in the family look.

Part 2 of the Reports group (#2760, step A5 of #2420) moves Financial
stewardship and the Campaign Family directory, with their refusal pages, onto
the converted base, ``admin-page.html``; part 1's Response dashboard and
Campaign comparison (#2759) are here too, since part 2 changes their notices
(the Reports sheet's notice grid and spacing). On each page, at 1366 and
320 px and in the light and dark schemes: no classic body, nothing past the
window's edge (a wide table scrolls in its own box), every family notice's
icon beside its words, and no axe violation. What each page does is held by
its own tests (``test_financial_report.py``, ``test_directories.py``,
``test_response_dashboard.py``, ``test_campaign_comparison.py``); that every
visible colour follows the scheme is ``test_dark_scheme.py``'s.
"""

import pytest

from .test_components import axe_violations
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGES = (
    # Part 1's pages in a state that shows a notice: a Testing rehearsal,
    # and a comparison with no past campaigns imported.
    "/response-dashboard-rehearsal",
    "/campaign-comparison-empty",
    "/financial-report",
    "/financial-error-400",
    "/family-directory",
    "/directory-error-400",
)
# Each family notice in the page's content: whether its icon sits before its
# words on the same line, and whether it ends inside the window.
NOTICES = """() => [...document.querySelectorAll('main .notice')]
  .filter((notice) => notice.checkVisibility()
      && notice.querySelector(':scope > .icon'))
  .map((notice) => {
    const icon = notice.querySelector(':scope > .icon').getBoundingClientRect();
    const body = notice.querySelector(':scope > .notice-body').getBoundingClientRect();
    const box = notice.getBoundingClientRect();
    return {
      text: notice.textContent.trim().slice(0, 30),
      beside: icon.right <= body.left
        && icon.top < body.bottom && body.top < icon.bottom,
      inside: box.left >= 0 && box.right <= document.documentElement.clientWidth,
    };
  })"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", PAGES)
def test_each_page_fits_and_is_accessible(
    page, component_origin, axe_source, path, width, scheme
):
    """The page is converted, fits its window and is axe-clean, its notices
    each with the icon beside the words, in either scheme."""
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    styled(page)
    visible(page.locator("main h1"))
    assert page.locator(".classic-body").count() == 0
    # The page never scrolls sideways; a wide table may still scroll in its
    # own box (UI-R-030). Financial stewardship's typical rows (long names,
    # every share method's chip, Edited and Staff chips, all on one line,
    # #1544) are wider than its box even at 1366 px, as on the classic page.
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    notices = page.evaluate(NOTICES)
    # Each page shows at least one notice: the refusal, or a report's own.
    assert notices, path
    assert [n for n in notices if not (n["beside"] and n["inside"])] == []
    assert axe_violations(page, axe_source) == []
    assert problems == []
