"""Testing answers on the review lists and Financial stewardship (#3151).

While the site is in Testing mode, Pledges, Limitations, Additional
information and a request's page, and Financial stewardship show the current
rehearsal's answers read-only: the shared notice above them, no row action or
box, and the export unavailable with its reason. Review one at a time says
why none can be started, with no form. Each page is the real template over
sample rows. In Chromium and WebKit, on a 320 px phone and a desktop.
"""

import pytest

from .financial_components import TESTING as FINANCIAL
from .information_components import TESTING as INFORMATION
from .information_components import TESTING_ITEM
from .limitations_components import TESTING as LIMITATIONS
from .pledges_components import TESTING as PLEDGES
from .review_wizard_components import TESTING_START_PATH
from .test_bulk_bar import assert_accessible
from .waits import has_text, visible

pytestmark = [
    pytest.mark.parametrize("browser_engine", ["chromium", "webkit"], indirect=True),
    pytest.mark.parametrize("width", [320, 1280]),
]


def assert_fits(page, notice, width):
    """The notice, and the page, fit the window's width."""
    box = notice.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize(
    ("path", "name"),
    [
        (PLEDGES, "pledges"),
        (LIMITATIONS, "limitations"),
        (INFORMATION, "information"),
        (FINANCIAL, "financial"),
    ],
)
def test_testing_answers_are_listed_read_only(
    page, component_origin, axe_source, path, name, width
):
    """The notice comes before the table, no row offers an action, and every
    export button is unavailable, described by the line saying why."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    notice = page.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    assert "going live deletes it" in notice.inner_text()
    table = page.locator("[data-table-region] table").first
    assert notice.bounding_box()["y"] < table.bounding_box()["y"]
    assert table.locator("tbody tr").count() > 0
    assert page.locator("[data-row-action], [data-select-row]").count() == 0
    has_text(
        page.locator(f"#{name}-export-testing"),
        "Testing answers can't be exported yet.",
    )
    buttons = page.locator(f"#{name}-export-buttons button[name=format]")
    assert buttons.count() == 3
    for button in buttons.all():
        assert button.is_disabled()
        described = button.get_attribute("aria-describedby").split()
        assert f"{name}-export-testing" in described
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)


def test_a_testing_requests_page_is_read_only(
    page, component_origin, axe_source, width
):
    """An Information request's page shows the notice above the request and
    its contact details, and points at no decision."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TESTING_ITEM)
    notice = page.locator("[data-testing-answers]")
    visible(notice)
    item = page.locator("#information-item")
    assert notice.bounding_box()["y"] < item.bounding_box()["y"]
    visible(page.locator("#information-contact"))
    assert "Decide this request" not in item.inner_text()
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)


def test_no_review_can_be_started(page, component_origin, axe_source, width):
    """Review one at a time's start page says why, with no form to fill in."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TESTING_START_PATH)
    notice = page.locator("#review-start-testing")
    has_text(
        notice,
        "Testing answers can't be reviewed yet, so there is nothing to review "
        "one at a time. The Review work lists show them.",
    )
    assert page.locator("#review-wizard-start").count() == 0
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)
