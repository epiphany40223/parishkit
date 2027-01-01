"""The parish's own questions on Pages and emails (#1063), under the Family pages.

A question's fields open in its row; adding, moving and deleting wait for the tab's one
Save. The pages are ``content_catalog_components``'. What the server makes of the fields
is in ``../test_question_screens.py`` and
``../database/test_question_editor_postgresql.py``, whose ``draw`` posts the same names.
"""

import re
from urllib.parse import parse_qs

import pytest

from .content_catalog_components import (
    ASK_FIVE,
    ASK_LOCKED,
    ASK_NEW_REVIEW,
    ASK_REFUSED,
    ASK_REVIEW,
    ASK_SHORT,
    ASK_THREE,
    ORDER_POST,
    OWN_TWO,
)
from .review_helpers import answer_reviews
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import (
    focused,
    greyed,
    has_attribute,
    has_count,
    has_text,
    hidden,
    same_place,
    visible,
)

CHROMIUM = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
EVERY = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SAID = "[data-question-said]"
VISIT, HOW, HALL = (
    "I would like a visit from a priest",
    "How do you usually come to Mass?",
    "What would you like to see in our new hall?",
)
WIDE = "document.documentElement.scrollWidth <= innerWidth"
# What stands above an open question, and the panel's own header: none of it moves.
ABOVE = """() => ['.page-order .panel', '#questions-title', '#question-add',
    '#questions-lead', '.question-rows']
  .flatMap((name) => {
    const box = document.querySelector(name).getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY];
  })"""
# The order the form would post, without the spare row.
POSTED = """() => new FormData(document.getElementById('page-order-form'))
  .getAll('question').slice(0, -1)"""

DROPPED = """() => new FormData(document.getElementById('page-order-form'))
  .getAll('question_drop')"""


def panel(page):
    """The panel of the parish's own questions."""
    return page.get_by_role("group", name="Your own questions")


def row(page, number):
    """One question's row, by its number."""
    return page.locator(f'[data-question="{number}"]')


def trash(page, number):
    """The trash can of one question."""
    actions = row(page, number).locator(".page-order-actions")
    return actions.get_by_role("button", name=re.compile("^Delete"))


def save(page):
    """The Save under the questions."""
    return panel(page).get_by_role("button", name="Save", exact=True)


def add(page):
    """Press Add a question."""
    panel(page).get_by_role("button", name="Add a question").click()


@EVERY
def test_a_choose_one_is_added_refused_corrected_and_reviewed(page, component_origin):
    """Its fields open in place, with two choices to fill in. A refusal opens nothing
    new: it is said at the field, and in a summary at the top of the panel."""
    address = {"address": ORDER_POST}
    reviews = answer_reviews(page, component_origin, ASK_REFUSED, status=400, **address)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    visible(panel(page).get_by_text("You have no questions of your own yet."))
    above = page.evaluate(ABOVE)
    add(page)
    new = row(page, 1)
    words = new.get_by_label("Question", exact=True)
    focused(words)
    has_text(page.locator(SAID), "Question added. Type its words.")
    hidden(panel(page).get_by_text("You have no questions of your own yet."))
    assert same_place(page.evaluate(ABOVE), above)
    # Nothing is typed, so there is nothing to save yet.
    greyed(save(page))
    has_count(new.locator(".choice-row:not([hidden])"), 2)
    new.get_by_label("Choice 1", exact=True).fill("By car")
    new.get_by_label("Choice 2", exact=True).fill("by car")
    new.get_by_role("button", name="Add a choice").click()
    focused(new.get_by_label("Choice 3", exact=True))
    assert save(page).is_enabled()
    held = page.get_by_role("button", name="Delete Our new hall")
    has_attribute(held, "aria-disabled", "true")
    save(page).click()
    summary = page.locator("[data-error-summary]")
    focused(summary)
    assert panel(page).locator("[data-error-summary]").count() == 1
    # What was said before the refusal doesn't stand beside it.
    has_text(page.locator(SAID), "")
    same = new.get_by_label("Choice 2", exact=True)
    has_attribute(same, "aria-invalid", "true")
    visible(new.locator("#q1-choices_error"))
    summary.get_by_role("link", name=re.compile("Type the question")).click()
    focused(words)
    words.fill("How do you come?")
    hidden(new.locator("#q1-words_error"))
    same.fill("On foot")
    hidden(new.locator("#q1-choices_error"))
    has_count(summary, 0)

    sent = parse_qs(reviews[0], keep_blank_values=True)
    assert sent["question"] == ["1", "2"] and sent["q1-kind"] == ["choice"]
    assert sent["q1-c2"] == ["by car"] and sent["save"] == ["questions"]
    page.unroute_all()
    answer_reviews(page, component_origin, ASK_NEW_REVIEW, **address)
    save(page).click()
    dialog = page.get_by_role("dialog", name="Save the questions?")
    visible(dialog.get_by_text(f"New on “Family information”: “{HOW}”."))
    visible(dialog.get_by_text(f"{HOW} (required)"))
    dialog.get_by_role("button", name="Save").click()
    has_text(page.locator("#page-questions-outcome"), re.compile("^Your own questions"))
    # The list is drawn anew: this sample's next state has no questions, so the row that
    # was typed is gone, and nothing is left to save.
    visible(panel(page).get_by_text("You have no questions of your own yet."))
    greyed(save(page))
    # Only the refusal itself.
    assert all(problem.startswith("400 ") for problem in problems)


@EVERY
def test_a_kind_shows_what_it_needs_and_moves_nothing(page, component_origin):
    """A tick box can't be mandatory, and says why where the note was; the choices
    stand last."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    add(page)
    new = row(page, 1)
    fields = """() => [...document.querySelectorAll('[data-question="1"] :is(textarea, '
        + '[name=q1-page], [name=q1-mandatory], [name=q1-kind])')].flatMap((node) => {
      const box = node.getBoundingClientRect();
      return [box.left + scrollX, box.top + scrollY];
    })"""
    before = page.evaluate(fields)
    must = new.get_by_role("checkbox", name="Mandatory")
    must.check()
    new.get_by_role("radio", name="Tick box").check()
    expect(must).to_be_disabled()
    visible(new.get_by_text("the only way on would be to tick it"))
    hidden(new.get_by_text("Staff who fill in the form"))
    hidden(new.get_by_role("group", name="Choices"))
    assert same_place(page.evaluate(fields), before)
    new.get_by_role("radio", name="Short answer").check()
    expect(must).to_be_enabled()
    visible(new.get_by_text("Staff who fill in the form"))
    assert same_place(page.evaluate(fields), before)
    new.get_by_label("Question", exact=True).fill("What should we ask?")
    new.get_by_label("Page", exact=True).select_option("closing")
    new.get_by_role("button", name="Close").click()
    hidden(new.get_by_label("Question", exact=True))
    has_text(
        new.locator("[data-question-facts]"), "Short answer · Closing page · Mandatory"
    )
    # Deleted, typed as it is, it is gone, and the tab is as saved.
    new.get_by_role("button", name="Delete What should we ask?").click()
    hidden(new)
    greyed(save(page))
    focused(panel(page).get_by_role("button", name="Add a question"))
    # The next one is empty, with a number of its own.
    add(page)
    has_text(new.get_by_label("Question", exact=True), "")
    assert new.get_by_role("radio", name="Choose one").is_checked()
    assert not must.is_checked()
    assert new.get_by_label("Page", exact=True).input_value() == "welcome"
    has_count(new.locator(".choice-row:not([hidden])"), 2)
    assert problems == []


@EVERY
def test_questions_move_and_leave_the_list_at_once(page, component_origin):
    """By the Position menu; put back as saved, there is nothing to save. A deleted one
    is still sent, marked, and focus goes to the row beside it."""
    problems = open_page(page, component_origin, ASK_THREE, width=1366)
    place = panel(page).get_by_role(
        "combobox", name=re.compile(f"^Position of {VISIT}")
    )
    place.focus()
    place.select_option("3")
    focused(place)
    has_text(page.locator(SAID), f"“{VISIT}” moved to position 3 of 3.")
    assert page.evaluate(POSTED) == ["2", "3", "1"]
    # The pages above keep their own order and words.
    has_text(page.locator("[data-page-order-said]"), "")
    assert save(page).is_enabled()
    place.select_option("1")
    greyed(save(page))
    # A saved question's choice; the kind only says what to do.
    how = row(page, 2)
    how.get_by_role("button", name="Edit").click()
    visible(how.get_by_text("To change the kind, delete this question"))
    how.get_by_role("combobox", name="Position of By bus").select_option("1")
    has_text(page.locator(SAID), "“By bus” moved to position 1 of 3.")
    how.get_by_role("button", name="Delete By car").click()
    hidden(how.locator("#q2-c1"))
    focused(how.get_by_role("button", name="Delete On foot"))
    has_text(page.locator(SAID), "“By car” will be deleted when you save.")
    how.get_by_role("button", name="Close").click()
    has_text(how.locator("[data-question-choices]"), "By bus · On foot")
    # A question: the next takes its place, else the one before.
    trash(page, 1).click()
    hidden(row(page, 1))
    focused(trash(page, 2))
    has_text(panel(page).locator("[data-question-few]"), "2 of 10 questions.")
    trash(page, 3).click()
    focused(trash(page, 2))
    trash(page, 2).click()
    focused(panel(page).get_by_role("button", name="Add a question"))
    visible(panel(page).get_by_text("You have no questions of your own yet."))
    assert page.evaluate(POSTED) == ["1", "2", "3"]
    assert page.evaluate(DROPPED) == ["1", "2", "3"]
    assert save(page).is_enabled()
    assert problems == []


@CHROMIUM
def test_a_row_added_and_deleted_again_is_no_change(page, component_origin):
    """A question or a choice in which nothing was typed, and a typed question that
    was moved too: the tab is as saved, wherever the row stood."""
    problems = open_page(page, component_origin, ASK_THREE, width=1366)
    add(page)
    greyed(save(page))
    trash(page, 4).click()
    focused(trash(page, 3))
    greyed(save(page))
    how = row(page, 2)
    how.get_by_role("button", name="Edit").click()
    how.get_by_role("button", name="Add a choice").click()
    greyed(save(page))
    how.get_by_role("button", name="Delete New choice").click()
    focused(how.get_by_role("button", name="Delete By bus"))
    greyed(save(page))
    # Two at once, deleted in the order they came, each with a number of its own.
    for number in (4, 5):
        add(page)
        row(page, number).get_by_label("Question", exact=True).fill(f"Q{number}")
    place = panel(page).get_by_role("combobox", name="Position of Q4")
    place.select_option("1")
    assert save(page).is_enabled()
    trash(page, 4).click()
    add(page)
    focused(row(page, 4).get_by_label("Question", exact=True))
    numbers = page.evaluate(POSTED)
    assert len(set(numbers)) == len(numbers)
    trash(page, 4).click()
    trash(page, 5).click()
    greyed(save(page))
    assert problems == []


@EVERY
def test_a_double_click_deletes_one(page, component_origin):
    """The next row's trash can is under the pointer after the first click."""
    problems = open_page(page, component_origin, ASK_FIVE, width=1366)
    trash(page, 4).scroll_into_view_if_needed()
    trash(page, 4).dblclick()
    hidden(row(page, 4))
    assert page.evaluate(DROPPED) == ["4"]
    how = row(page, 2)
    how.get_by_role("button", name="Edit").click()
    how.get_by_role("button", name="Delete By car").dblclick()
    assert page.evaluate(DROPPED.replace("question_drop", "q2-drop")) == ["1"]
    has_count(how.locator(".choice-row:not([hidden])"), 2)
    assert problems == []


@EVERY
def test_a_question_left_with_one_choice_shows_a_place_to_type(page, component_origin):
    """The summary's link leads to it, and typing there takes the error away."""
    address = {"address": ORDER_POST}
    answer_reviews(page, component_origin, ASK_SHORT, status=400, **address)
    problems = open_page(page, component_origin, ASK_THREE, width=1366)
    how = row(page, 2)
    how.get_by_role("button", name="Edit").click()
    how.get_by_role("button", name="Delete On foot").click()
    how.get_by_role("button", name="Delete By bus").click()
    how.get_by_role("button", name="Close").click()
    save(page).click()
    summary = page.locator("[data-error-summary]")
    link = summary.get_by_role("link", name=re.compile("Type at least two choices"))
    link.click()
    place = how.get_by_role("textbox", name="Choice 2", exact=True)
    focused(place)
    has_attribute(place, "aria-invalid", "true")
    has_attribute(place, "id", "q2-c4")
    place.fill("By tram")
    has_count(summary, 0)
    hidden(how.locator("#q2-choices_error"))
    assert all(problem.startswith("400 ") for problem in problems)


@CHROMIUM
def test_the_handle_drags_a_question_and_not_the_pages(page, component_origin):
    """The two lists of one form don't answer for each other."""
    problems = open_page(page, component_origin, ASK_THREE, width=1366)
    handle = row(page, 3).locator("[data-reorder-handle]").first
    handle.scroll_into_view_if_needed()
    start, end = handle.bounding_box(), row(page, 1).bounding_box()
    page.mouse.move(start["x"] + 4, start["y"] + 4)
    page.mouse.down()
    page.mouse.move(start["x"] + 4, end["y"] + 4, steps=6)
    page.mouse.up()
    has_text(page.locator(SAID), re.compile("moved to position 1 of 3"))
    assert page.evaluate(POSTED) == ["3", "1", "2"]
    has_text(page.locator("[data-page-order-said]"), "")
    assert problems == []


@CHROMIUM
def test_the_fifth_question_warns_and_the_tenth_is_the_last(page, component_origin):
    """In the header, in room it always has."""
    problems = open_page(page, component_origin, ASK_THREE, width=1366)
    above = page.evaluate(ABOVE)
    button = panel(page).get_by_role("button", name="Add a question")
    note = panel(page).locator("[data-question-many]")
    hidden(note)
    for number in range(4, 11):
        add(page)
        row(page, number).get_by_label("Question", exact=True).fill(f"Q{number}")
        assert same_place(page.evaluate(ABOVE), above)
        if number > 4:
            has_text(
                note,
                re.compile(rf"You have {number} questions; 10 is the most\. Each one"),
            )
    has_attribute(button, "aria-disabled", "true")
    button.click(force=True)
    has_count(panel(page).locator(".question-row:not([hidden])"), 10)
    row(page, 10).get_by_role("button", name="Delete Q10").click()
    has_attribute(button, "aria-disabled", "false")
    assert problems == []


@CHROMIUM
def test_after_go_live_the_questions_only_show(page, component_origin):
    """With the reason; the pages still move."""
    problems = open_page(page, component_origin, ASK_LOCKED, width=1366)
    visible(panel(page).get_by_text("These questions can't change once the campaign"))
    has_count(panel(page).locator(".question-row"), 5)
    visible(row(page, 2).get_by_text("Choose one · Family information · Mandatory"))
    assert panel(page).locator("button, input, select, textarea").count() == 0
    has_count(page.locator("#page-order-form").get_by_role("button", name="Save"), 1)
    assert problems == []


@CHROMIUM
@pytest.mark.parametrize(("width", "scheme"), [(1366, "light"), (320, "dark")])
def test_the_questions_fit_and_pass_axe(
    page, component_origin, axe_source, width, scheme
):
    """UI-R-030 and UI-A-002: empty, open, refused, deleted, reviewed and locked."""
    answer_reviews(page, component_origin, ASK_REVIEW, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=width, scheme=scheme)

    def fits():
        """Nothing is wider than the window, and axe finds nothing."""
        assert page.evaluate(WIDE) and axe_violations(page, axe_source) == []

    fits()
    add(page)
    fits()
    page.goto(component_origin + ASK_FIVE)
    row(page, 2).get_by_role("button", name="Edit").click()
    row(page, 1).get_by_role("button", name=re.compile("^Delete")).click()
    fits()
    save(page).click()
    dialog = page.get_by_role("dialog", name="Save the questions?")
    visible(dialog.get_by_text("As a Family sees it"))
    visible(dialog.get_by_text("taken out of the text of “Family information”"))
    fits()
    page.goto(component_origin + ASK_LOCKED)
    fits()
    assert problems == []
