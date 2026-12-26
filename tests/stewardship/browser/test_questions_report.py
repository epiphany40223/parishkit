"""Answers to your questions (#1063) on the new base, in each engine.

Each state fits 1366 and 320 px with no sideways page scroll (a wide table scrolls
inside its own region, UI-R-030), loads no classic sheet and passes axe in light and
dark (UI-A-002). Its table sorts in place (ui-v1.js), the Answer menu offers the chosen
question's answers at once, and an in-place Apply keeps both menus and the download on
what the table lists.
"""

import pytest

from .question_answers_components import (
    BUS,
    EARLIER,
    NO_MATCH,
    NOBODY,
    NOT_ASKED,
    PATH,
    TESTING,
    TOO_LONG,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_memberships_to_renew import LAYOUT
from .test_table_sorting import MARK, MARKED, sort_heading
from .waits import has_attribute, has_count, has_text, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGE = "Answers to your questions"
REFUSED = "Answers to your questions unavailable"
PAGES = {
    PATH: PAGE,
    BUS: PAGE,
    TESTING: PAGE,
    TOO_LONG: PAGE,
    NO_MATCH: PAGE,
    NOBODY: PAGE,
    NOT_ASKED: PAGE,
    "/question-answers-error-400": REFUSED,
    "/question-answers-error-503": REFUSED,
}
FAMILIES = "#table tbody th[scope=row]"
EVERY = ["Every answer", "With an answer (15)", "Without an answer (15)"]
WAYS = [
    "Every answer",
    "By car (4)",
    "By bus (3)",
    "On foot (1)",
    "A choice since removed (1)",
    "No answer (1)",
]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_the_page_fits_and_passes_axe(
    page, component_origin, axe_source, path, width, scheme
):
    """No classic sheet, no sideways scroll, nothing past the page column, the page's
    heading and no axe violation."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_the_table_sorts_in_place(page, component_origin):
    """A heading re-sorts the table in place; the page never reloads."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    has_count(page.locator("#table tbody tr"), 30)
    assert page.locator(FAMILIES).first.inner_text() == "Abbott, Ruth"
    page.locator("#table").get_by_role("link", name="Family (sort descending)").click()
    has_text(page.locator(FAMILIES).first, "Ito, Naomi")
    has_attribute(sort_heading(page, "family"), "aria-sort", "descending")
    assert page.evaluate(MARKED) == "kept"


def test_the_answers_offered_follow_the_question(page, component_origin):
    """Choosing a question offers its own answers with their counts, from "Every
    answer" on, before anything is applied; Apply then lists them in place, and the
    download takes the same filters. Every question brings the general choices back."""
    page.route(
        lambda url: url.startswith(component_origin + PATH + "?") and "=2-4" in url,
        lambda route: route.fulfill(
            response=route.fetch(url=component_origin + BUS, method="GET")
        ),
    )
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    question, answer = page.locator("#question-filter"), page.locator("#answer-filter")
    choices = answer.locator("option")
    assert choices.all_text_contents() == EVERY
    question.select_option("2")
    assert choices.all_text_contents() == WAYS
    assert answer.input_value() == ""
    answer.select_option("2-4")
    question.select_option("1")
    assert choices.all_text_contents() == [
        "Every answer",
        "Ticked (3)",
        "Not ticked (7)",
    ]
    assert answer.input_value() == ""
    question.select_option("")
    assert choices.all_text_contents() == EVERY
    question.select_option("2")
    answer.select_option("2-4")
    has_count(page.locator("#table tbody tr"), 30)
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator("#table tbody tr"), 3)
    assert (question.input_value(), answer.input_value()) == ("2", "2-4")
    assert choices.all_text_contents() == WAYS
    export = page.locator("#table-export")
    assert export.locator("[name=question]").input_value() == "2"
    assert export.locator("[name=answer]").input_value() == "2-4"
    assert page.evaluate(MARKED) == "kept"


def test_clear_filters_lists_everything_again(page, component_origin):
    """From an address with both filters, Clear filters empties both menus and offers
    the general answers again."""
    page.route(
        lambda url: url.startswith(component_origin + PATH + "?") and "=2-4" in url,
        lambda route: route.fulfill(
            response=route.fetch(url=component_origin + BUS, method="GET")
        ),
    )
    page.route(
        lambda url: url.startswith(component_origin + PATH + "?") and "=2-4" not in url,
        lambda route: route.fulfill(
            response=route.fetch(url=component_origin + PATH, method="GET")
        ),
    )
    page.goto(component_origin + PATH + "?question=2&answer=2-4")
    has_count(page.locator("#table tbody tr"), 3)
    page.get_by_role("button", name="Clear filters").click()
    has_count(page.locator("#table tbody tr"), 30)
    assert page.locator("#question-filter").input_value() == ""
    assert page.locator("#answer-filter option").all_text_contents() == EVERY


def opened_earlier(page, component_origin):
    """The page as it was drawn before the last four Families submitted; what it reads
    from then on is of now."""
    drawn = []

    def answer(route):
        """The first read is the earlier page; a filtered one has By bus chosen."""
        url = route.request.url
        path = PATH if drawn else EARLIER
        drawn.append(url)
        if "=2-4" in url:
            path = BUS
        route.fulfill(response=route.fetch(url=component_origin + path, method="GET"))

    page.route(lambda url: url.split("?")[0] == component_origin + PATH, answer)
    page.goto(component_origin + PATH)
    has_count(page.locator("#table tbody tr"), 18)


def test_the_counts_follow_an_answer_taken_in_place(page, component_origin):
    """After Apply every question's choices have the counts of now, with a choice that
    is new since the page loaded; the answer chosen stays chosen."""
    opened_earlier(page, component_origin)
    page.evaluate(MARK)
    question, answer = page.locator("#question-filter"), page.locator("#answer-filter")
    choices = answer.locator("option")
    question.select_option("2")
    assert choices.all_text_contents() == [
        "Every answer",
        "By car (2)",
        "By bus (2)",
        "On foot (1)",
        "No answer (1)",
    ]
    answer.select_option("2-4")
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator("#table tbody tr"), 3)
    assert choices.all_text_contents() == WAYS
    assert answer.input_value() == "2-4"
    question.select_option("1")
    assert choices.all_text_contents() == [
        "Every answer",
        "Ticked (3)",
        "Not ticked (7)",
    ]
    assert page.evaluate(MARKED) == "kept"


def test_the_counts_are_of_now_after_clear(page, component_origin):
    """It sets the Question menu by script, which fills the Answer menu again: the
    older counts never come back, whichever question is chosen next."""
    opened_earlier(page, component_origin)
    question, answer = page.locator("#question-filter"), page.locator("#answer-filter")
    choices = answer.locator("option")
    question.select_option("2")
    answer.select_option("2-4")
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator("#table tbody tr"), 3)
    page.get_by_role("button", name="Clear filters").click()
    has_count(page.locator("#table tbody tr"), 30)
    assert choices.all_text_contents() == EVERY
    assert (question.input_value(), answer.input_value()) == ("", "")
    question.select_option("2")
    assert choices.all_text_contents() == WAYS


def test_the_pdf_of_a_long_list_is_unavailable_with_its_reason(page, component_origin):
    """The line stands under the buttons, which stay where they are, and goes when the
    filters list few enough rows."""
    page.route(
        lambda url: url.split("?")[0] == component_origin + PATH,
        lambda route: route.fulfill(
            response=route.fetch(
                url=component_origin
                + (BUS if "=2-4" in route.request.url else TOO_LONG),
                method="GET",
            )
        ),
    )
    page.goto(component_origin + PATH)
    pdf = page.get_by_role("button", name="Export PDF")
    reason = page.locator("#question-answers-pdf-limit")
    has_text(
        reason,
        "The PDF is limited to 500 rows: choose one question, or XLSX or CSV.",
    )
    assert pdf.is_disabled()
    assert pdf.get_attribute("aria-describedby") == "question-answers-pdf-limit"
    assert page.get_by_role("button", name="Export CSV").is_enabled()
    top, bottom = pdf.bounding_box(), reason.bounding_box()
    assert bottom["y"] >= top["y"] + top["height"]
    page.locator("#question-filter").select_option("2")
    page.locator("#answer-filter").select_option("2-4")
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator("#table tbody tr"), 3)
    assert pdf.is_enabled() and reason.is_hidden()


def test_an_answer_keeps_its_lines_and_the_systems_words_are_muted(
    page, component_origin
):
    """A Family's own words show whole, with their line breaks."""
    page.goto(component_origin + PATH)
    cell = page.locator("#table td", has_text="Coffee after")
    assert cell.locator("br").count() == 1
    assert page.locator("#table .cell-blank").all_inner_texts().count("Not ticked") == 7


def test_the_testing_notice_is_in_the_table_region(page, component_origin):
    """The Testing answers notice redraws with the rows it describes."""
    page.goto(component_origin + TESTING)
    notice = page.locator("#table [data-testing-answers]")
    assert notice.inner_text().startswith("Testing answers:")
