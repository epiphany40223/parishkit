"""A day of review work keeps its place (#4348).

A decided row leaves a list filtered to To review: focus goes to the row that
took its place, not above the table; Enter in a filter's field keeps focus there;
a bulk decision that is unavailable is said, not only shown; and each Show all
says of what. The pages are ``review_worklist_components``'.
"""

import pytest

from .census_components import PATH as CENSUS
from .review_worklist_components import (
    ACCEPTED,
    BULKED,
    LEFT_NOTICE,
    LEFT_REFUSED,
    MIXED_LEFT,
    PATH,
    QUEUE,
    QUEUE_LAST_PAGE,
    left,
)
from .test_bulk_bar import assert_accessible
from .test_review_worklist import icon, name, posts_to, row
from .test_table_sorting import MARK, MARKED
from .waits import available, focused, has_count, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HINT = (
    "Not every ticked row offers that action. Tick changes at the same "
    "stage, or use each row's own buttons."
)
# Where ``node`` is in the window, to the pixel, and how far the page scrolled.
AT = "node => [Math.round(node.getBoundingClientRect().top), Math.round(scrollY)]"


def decide(page, index, label="Accept"):
    """Decide row ``index`` by keyboard: Enter, then Record in the dialog."""
    icon(page, index, label).focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#worklist-decide-dialog")
    dialog.get_by_role("button", name="Record").press("Enter")
    hidden(dialog)


def said(page, words):
    """The page's status line says ``words``."""
    has_text(page.get_by_role("status").filter(has_text=words), words)


@pytest.mark.parametrize(
    ("answer", "index", "then"),
    [("first", 0, 1), ("middle", 6, 7), ("last", 11, 10), ("last-paged", 11, 12)],
)
def test_focus_goes_to_the_row_in_the_decided_ones_place(
    page, component_origin, answer, index, then
):
    """The next row, or for the last one the row a later page gave, else the one
    before it; on the same action, so Enter decides on, from a dialog whose focus
    is on Cancel. The row stands where the decided one stood, and what was
    decided is still said."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(component_origin + QUEUE)
    page.evaluate(MARK)
    posts_to(page, component_origin, left(answer), path=QUEUE)
    icon(page, index, "Accept").focus()
    before = row(page, index).evaluate(AT)
    decide(page, index)
    focused(icon(page, then, "Accept"))
    assert row(page, index).count() == 0
    said(page, LEFT_NOTICE)
    if then > index:
        assert row(page, then).evaluate(AT) == before
    page.keyboard.press("Enter")
    dialog = page.locator("#worklist-decide-dialog")
    has_text(dialog.locator("h2"), f"Accept {name(then)}?")
    focused(dialog.get_by_role("button", name="Cancel"))
    assert page.evaluate(MARKED) == "kept"


def test_a_row_with_only_a_link_is_passed_over(page, component_origin):
    """Enter on a link would leave the page, in the rhythm in which it opens the
    next dialog: focus goes on to the row that can be decided here."""
    page.goto(component_origin + QUEUE)
    posts_to(page, component_origin, left("link"), path=QUEUE)
    decide(page, 6)
    visible(row(page, 7).get_by_role("link", name="Open in Pledges"))
    focused(icon(page, 8, "Accept"))


def test_after_the_last_page_the_row_before_has_focus(page, component_origin):
    """The last page's only row is decided, so the page before is shown: its last
    row is the one before the decided one."""
    page.goto(component_origin + QUEUE_LAST_PAGE)
    assert row(page, 24).count() == 0
    posts_to(page, component_origin, left("page-before"), path=QUEUE)
    decide(page, 25)
    focused(icon(page, 24, "Accept"))


def test_a_row_without_that_action_gives_its_first(page, component_origin):
    """The next row was accepted already, so its Ignore is unavailable: focus is
    on its Accept, the first button there that does something."""
    page.goto(component_origin + PATH)
    posts_to(page, component_origin, MIXED_LEFT)
    decide(page, 1, "Ignore")
    focused(icon(page, 2, "Accept"))


@pytest.mark.parametrize("width", [320, 1366])
def test_the_page_scrolls_only_to_a_row_out_of_view(page, component_origin, width):
    """A row in view gets focus where it is, in the table and in the cards."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + QUEUE)
    posts_to(page, component_origin, left("middle"), path=QUEUE)
    row(page, 6).evaluate("node => node.scrollIntoView({block: 'center'})")
    _top, scrolled = row(page, 6).evaluate(AT)
    icon(page, 6, "Accept").click()
    page.locator("#worklist-decide-dialog").get_by_role("button", name="Record").click()
    focused(icon(page, 7, "Accept"))
    assert row(page, 7).evaluate(AT)[1] == scrolled
    assert icon(page, 7, "Accept").evaluate(
        "node => node.getBoundingClientRect().bottom <= innerHeight"
    )


def test_no_row_left_gives_the_notice_line(page, component_origin, axe_source):
    """Its words are the only thing left to go to."""
    page.goto(component_origin + QUEUE)
    posts_to(page, component_origin, left("none"), path=QUEUE)
    decide(page, 3)
    focused(page.locator("#worklist-notice"))
    has_text(page.locator("#worklist-notice"), LEFT_NOTICE)
    assert_accessible(page, axe_source)


def test_a_decision_not_recorded_keeps_the_notice_line(page, component_origin):
    """The row is gone since somebody else decided it: the line says so, and has
    focus as before."""
    page.goto(component_origin + QUEUE)
    posts_to(page, component_origin, left("refused"), path=QUEUE)
    decide(page, 6)
    focused(page.locator("#worklist-notice"))
    has_text(page.locator("#worklist-notice"), LEFT_REFUSED)


@pytest.mark.parametrize(
    ("answer", "then"), [("ticked", 7), ("next-page", 12), ("none", None)]
)
def test_ticked_rows_leave_together(page, component_origin, answer, then):
    """Focus goes to the row after the first ticked one that is still listed, to
    the next page's first when the whole page was decided, or the notice line."""
    page.goto(component_origin + QUEUE)
    posts_to(page, component_origin, left(answer), path=QUEUE)
    if answer == "ticked":
        for index in (4, 5, 6):
            page.get_by_label(f"Select {name(index)}").check()
    else:
        page.get_by_role("button", name="Select all").click()
    accept = page.locator(".bulk-bar").get_by_role("button", name="Accept", exact=True)
    available(accept)
    accept.click()
    dialog = page.locator("#worklist-bulk-dialog")
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    focused(
        page.locator("#worklist-notice") if then is None else icon(page, then, "Accept")
    )


def test_ticked_rows_that_stay_give_the_first_of_them(page, component_origin):
    """On every stage the decided rows stay, and focus is on the first one's
    button, now pressed."""
    page.goto(component_origin + PATH)
    posts_to(page, component_origin, BULKED)
    for index in (0, 1):
        page.get_by_label(f"Select {name(index)}").check()
    page.locator(".bulk-bar").get_by_role("button", name="Accept", exact=True).click()
    dialog = page.locator("#worklist-bulk-dialog")
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    focused(icon(page, 0, "Accept"))
    assert icon(page, 0, "Accept").get_attribute("aria-pressed") == "true"


def test_enter_in_a_filters_field_keeps_focus_there(page, component_origin):
    """The next name can be typed at once; a press of Apply filters keeps focus on
    the button, by mouse and by keyboard."""
    page.goto(component_origin + PATH)
    posts_to(page, component_origin, ACCEPTED)
    answered = page.locator("#worklist-notice")
    search = page.get_by_label("Search name")
    apply = page.get_by_role("button", name="Apply filters")
    search.fill("Smith")
    search.press("Enter")
    visible(answered.locator("[data-confirm-announce]"))
    focused(search)
    page.keyboard.press("End")
    page.keyboard.type("son")
    assert search.input_value() == "Smithson"
    apply.press("Enter")
    focused(apply)
    page.goto(component_origin + PATH)
    page.get_by_label("Search name").fill("Smith")
    page.get_by_role("button", name="Apply filters").click()
    visible(answered.locator("[data-confirm-announce]"))
    focused(apply)


def test_an_answer_leaves_someone_who_went_on_alone(page, component_origin):
    """Enter in Search name, then on to Stage while the answer is out: focus stays
    there when it comes, so no key goes into the wrong field."""
    page.goto(component_origin + PATH)
    held = []
    page.route("**" + PATH, lambda route: held.append(route))
    search, stage = page.get_by_label("Search name"), page.locator("#worklist-stage")
    search.fill("Smith")
    try:
        with page.expect_request(lambda request: request.method == "POST"):
            search.press("Enter")
        visible(page.locator("#table[aria-busy=true]"))
        stage.focus()
    finally:
        for route in held:
            url = component_origin + ACCEPTED
            route.fulfill(response=route.fetch(url=url, method="GET"))
    visible(page.locator("#worklist-notice [data-confirm-announce]"))
    has_count(page.locator("#table-filters button[aria-busy]"), 0)
    focused(stage)
    assert search.input_value() == "Smith"


def test_the_bulk_reason_is_said_when_nothing_fits(page, component_origin):
    """With no button left to choose, none can have focus, and a screen reader
    would hear only the count. It is said once, not again with each tick, and not
    while the ticked rows still have a decision in common."""
    page.goto(component_origin + PATH)
    page.evaluate(
        """() => {
            window.heard = [];
            new MutationObserver((changes) => changes.forEach(({target}) => {
                const line = (target.closest ? target : target.parentElement)
                    ?.closest("[role=status]:not([data-selected-count])");
                if (line?.textContent.trim()) heard.push(line.textContent.trim());
            })).observe(document.body,
                {childList: true, characterData: true, subtree: true});
        }"""
    )
    count = page.locator("[data-selected-count]")
    page.get_by_label(f"Select {name(0)}").check()
    has_text(page.locator("[data-selection-hint]"), HINT)
    page.wait_for_timeout(200)
    assert page.evaluate("heard") == []
    page.get_by_label(f"Select {name(2)}").check()
    said(page, HINT)
    page.get_by_label(f"Select {name(4)}").check()
    has_text(count, "3 selected")
    page.wait_for_timeout(200)
    assert page.evaluate("heard") == [HINT]


def test_each_show_all_says_of_what(page, component_origin):
    """Its accessible name adds the column and the row (UI-A-003) to the words
    shown."""
    page.goto(component_origin + CENSUS)
    buttons = page.locator(".review-table .cell-more-button")
    assert {text.strip() for text in buttons.all_text_contents()} == {"Show all"}
    names = [button.get_attribute("aria-label") for button in buttons.all()]
    assert names and len(set(names)) == len(names), names
    assert all(text.startswith("Show all: ") for text in names), names
    assert any("Family's answer, Home address for Family 02" in text for text in names)
