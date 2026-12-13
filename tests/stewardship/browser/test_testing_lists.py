"""Testing answers on the review lists and Financial stewardship (#3151).

While the site is in Testing mode, Pledges, Limitations, Additional
information and a request's page, and Financial stewardship show the current
rehearsal's answers: the shared notice above them, each list's row actions and
boxes as for live answers, and the export unavailable with its reason. Review
one at a time's start page and run pages have the notice too. Each page is the
real template over sample rows. In Chromium and WebKit, on a 320 px phone and
a desktop.
"""

import pytest

from parishkit.stewardship.reports.information_worklist import UNSTORED

from .financial_components import TESTING as FINANCIAL
from .information_components import TESTING as INFORMATION
from .information_components import TESTING_ITEM, TESTING_UNSTORED
from .limitations_components import TESTING as LIMITATIONS
from .pledges_components import TESTING as PLEDGES
from .review_wizard_components import TESTING_PAGE_PATH, TESTING_START_PATH
from .test_bulk_bar import assert_accessible
from .waits import has_count, has_text, visible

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
def test_testing_answers_are_listed_under_the_notice(
    page, component_origin, axe_source, path, name, width
):
    """The notice comes before the table; a list's rows offer their actions,
    and Accept opens its dialog (Financial stewardship, a report, has none);
    every export button is unavailable, described by the line saying why."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    notice = page.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    assert "with every decision made on it" in notice.inner_text()
    table = page.locator("[data-table-region] table").first
    assert notice.bounding_box()["y"] < table.bounding_box()["y"]
    assert table.locator("tbody tr").count() > 0
    actions = page.locator("[data-row-action], [data-select-row]")
    if path == FINANCIAL:
        assert actions.count() == 0
    else:
        page.locator('[data-row-action="accept"]').first.click()
        visible(page.locator("dialog[open]"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.keyboard.press("Escape")
        has_count(page.locator("dialog[open]"), 0)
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


def test_a_testing_requests_page_has_the_notice(
    page, component_origin, axe_source, width
):
    """An Information request's page shows the notice above the request and
    its contact details, and points at where to decide it."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TESTING_ITEM)
    notice = page.locator("[data-testing-answers]")
    visible(notice)
    item = page.locator("#information-item")
    assert notice.bounding_box()["y"] < item.bounding_box()["y"]
    visible(page.locator("#information-contact"))
    assert "Decide this request" in item.inner_text()
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)


@pytest.mark.parametrize("path", [TESTING_START_PATH, TESTING_PAGE_PATH])
def test_review_one_at_a_time_has_the_notice(
    page, component_origin, axe_source, path, width
):
    """The notice is above the start page's form and above a run page's
    section, a leader's with the line about unpublished contact details."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    notice = page.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    start = path == TESTING_START_PATH
    below = page.locator("#review-wizard-start" if start else "[data-review-page]")
    visible(below)
    assert notice.bounding_box()["y"] < below.bounding_box()["y"]
    has_count(page.locator("[data-testing-contacts]"), 0 if start else 1)
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)


def test_a_text_without_a_request_says_why_under_its_stage(
    page, component_origin, axe_source, width
):
    """A Testing text sent before migration 0238 has no stored request, so
    its row offers no action, and the line under its stage says why: whole,
    on the row itself, outside the Family's two clamped lines (#3151, review
    of slice 3 part 2), which a long text fills."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TESTING_UNSTORED)
    notice = page.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    reason = page.locator(".stage-cell .help", has_text="This can't be decided")
    has_count(reason, 1)
    visible(reason)
    assert reason.inner_text() == str(UNSTORED)
    # Drawn whole, and not as part of the Family's words or their bubble.
    assert reason.evaluate(
        "e => !e.closest('.clamped') && e.scrollHeight <= e.clientHeight"
    )
    box = reason.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    row = reason.locator("xpath=ancestor::tr[1]")
    has_count(row.locator("[data-row-action], [data-select-row]"), 0)
    clamped = " ".join(row.locator(".clamped").all_inner_texts())
    assert "Please call us." in clamped and "This can't be decided" not in clamped
    assert_fits(page, notice, width)
    assert_accessible(page, axe_source)
