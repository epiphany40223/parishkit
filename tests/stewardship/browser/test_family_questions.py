"""The parish's own questions in the Family form (#1063).

What the server sends and stores is tested without a browser
(``../test_family_questions.py``, ``../test_stale_submit.py``) and in real Submits
(``../database/test_family_questions_postgresql.py``). The form here gets each
question from the server's own ``drawn_questions``.
"""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses.census import clean_text
from parishkit.stewardship.responses.questions import (
    MISSING,
    TEXT_LIMIT,
    validate_question_answers,
)
from parishkit.stewardship.responses.questions import drawn_questions as drawn

from ..family_pages_cases import choice, tick, written
from .test_family_boxes import SECTIONS, boxes_form, follows, recorder
from .test_family_page_order import opened
from .test_family_pages import AXE
from .test_family_response import advance, current_page, expect, review, show

one_engine = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
every_engine = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
both_sizes = pytest.mark.parametrize(
    "size", [(390, 844), (1366, 768)], ids=["phone", "computer"]
)
WAYS = [{"id": 1, "words": "By car"}, {"id": 4, "words": "On foot"}]
HOW, ASK, VISIT = "How do you come to Mass?", "What should we ask?", "I want a visit"
CHOOSE, WRITE = MISSING["choice"], MISSING["text"]
FULL = "Characters left: 0. Anything longer isn't kept."
# The slot of each page that takes questions, its key, its title, the part of its own
# that stands before a question, and whether Review has a section for it anyway.
PAGES = [
    ("welcome", "intro", "Welcome", "#cannot-attend", False),
    ("own_1", "own_1", "Our building", None, False),
    ("census", "household", "Family information", "#household-section", True),
    ("financial", "financial", "Financial stewardship", "#financial-section", True),
    ("closing", "closing", "Closing", None, False),
    (
        "additional",
        "additional",
        "Additional information",
        "#additional-information",
        True,
    ),
]


# What an element's aria-describedby finds: the first element with each ID, as a
# browser does.
DESCRIPTION = """e => (e.getAttribute('aria-describedby') || '').split(' ')
  .map((id) => document.getElementById(id)?.textContent).filter(Boolean).join(' ')"""


def asking(*rows, earlier=None, **design):
    """Every page on, asking these questions, after a response with ``earlier``."""
    prior = SimpleNamespace(answers={"questions": earlier}) if earlier else None
    form = boxes_form(**design)
    form["questions"] = drawn(rows, prior, closing=True)
    return form


def three(page="welcome", *, mandatory=True):
    """One question of each kind on a page."""
    must = {"mandatory": mandatory}
    return (
        tick(1, page),
        choice(2, page=page, choices=WAYS, **must),
        written(3, page, **must),
    )


def pledge(page):
    """Answer the pledge, which the way to the pages after it leads over."""
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")


def submit(page):
    """Submit from Review."""
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()


def places(page):
    """Where everything of the page shown stands in the document, in pixels."""
    return page.locator("[data-page]:not([hidden])").evaluate(
        """page => [...page.querySelectorAll('h1, .question, .question *')]
          .filter(e => !e.closest('.family-error-line') && e.getClientRects().length)
          .map(e => { const box = e.getBoundingClientRect();
            return [box.left, box.top + scrollY, box.width, box.height].map(Math.round);
          })"""
    )


@every_engine
@both_sizes
def test_next_marks_every_unanswered_question_and_nothing_moves(
    page, component_origin, axe_source, size
):
    """By the keyboard alone: the messages, focus on the first, then the answers."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    sent = []
    errors = opened(page, component_origin, asking(*three()), recorder(sent))
    group = page.get_by_role("group", name=f"{HOW} (required)", exact=True)
    car = group.get_by_role("radio", name="By car", exact=True)
    text = page.get_by_role("textbox", name=f"{ASK} (required)", exact=True)
    before = places(page)
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    assert current_page(page) == "intro"
    expect(car).to_be_focused()
    expect(page.locator("#question-2-inline-error")).to_have_text(CHOOSE)
    expect(page.locator("#question-3-inline-error")).to_have_text(WRITE)
    # Once for a screen reader, with how many more need an answer.
    expect(car).to_have_accessible_description(
        f"{CHOOSE} 1 more answer on this page needs checking."
    )
    assert places(page) == before
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    # Choosing clears that message only; Next then stops at the text.
    page.keyboard.press("Space")
    expect(page.locator("#question-2-inline-error")).to_be_hidden()
    expect(page.locator("#question-3-inline-error")).to_be_visible()
    page.keyboard.press("Enter")
    expect(text).to_be_focused()
    # Spaces alone are no answer.
    page.keyboard.type("   ")
    expect(page.locator("#question-3-inline-error")).to_be_hidden()
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    expect(text).to_be_focused()
    expect(page.locator("#question-3-inline-error")).to_have_text(WRITE)
    page.keyboard.type("When is choir?")
    assert places(page) == before
    # The tick box is optional and stays as it is.
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    assert current_page(page) == "own_1"
    pledge(page)
    assert review(page)
    submit(page)
    assert sent[0]["questions"] == {"2": 1, "3": "   When is choir?"}
    assert not errors


@every_engine
@both_sizes
def test_an_optional_choice_can_be_cleared(page, component_origin, size):
    """Its button keeps its room, and focus goes on to the first answer."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    sent = []
    form = asking(*three(mandatory=False))
    errors = opened(page, component_origin, form, recorder(sent))
    clear = page.get_by_role("button", name="Clear my answer")
    expect(clear).to_have_count(0)
    before = places(page)
    page.get_by_role("radio", name="On foot").focus()
    page.keyboard.press("Space")
    expect(clear).to_be_visible()
    expect(clear).to_have_accessible_description(HOW)
    assert places(page) == before
    clear.press("Enter")
    expect(clear).to_have_count(0)
    expect(page.get_by_role("radio", name="By car")).to_be_focused()
    expect(page.locator('input[name="question-2"]:checked')).to_have_count(0)
    expect(page.locator(".question .is-chosen")).to_have_count(0)
    assert places(page) == before
    # A tick and a text that are taken back are no answers either.
    page.get_by_label(VISIT).check()
    page.get_by_label(VISIT).uncheck()
    page.get_by_label(ASK).fill("Something")
    page.get_by_label(ASK).fill("")
    pledge(page)
    assert review(page)
    submit(page)
    assert sent[0]["questions"] == {}
    assert not errors


@one_engine
def test_a_mandatory_choice_has_no_way_back_to_none(page, component_origin):
    """Only an optional one can be cleared."""
    errors = opened(page, component_origin, asking(*three()))
    page.get_by_role("radio", name="On foot").check()
    expect(page.locator(".question-clear")).to_have_count(0)
    assert not errors


@one_engine
@pytest.mark.parametrize("placed", [True, False])
@pytest.mark.parametrize(("slot", "key", "title", "system", "section"), PAGES)
def test_a_question_stands_where_its_page_puts_it(
    page, component_origin, slot, key, title, system, section, placed
):
    """Among the page's words, or after the text and the page's own part; then in the
    page's section of Review, whose Edit goes back to it."""
    page.set_viewport_size({"width": 390, "height": 844})
    sent = []
    form = asking(*three(slot, mandatory=False))
    if placed:
        form["content"][slot] = ["<p>Above</p>", "question_3", "<p>Below</p>"]
    errors = opened(page, component_origin, form, recorder(sent))
    here = page.locator(f'[data-page="{key}"]')
    expect(page.locator(".question")).to_have_count(3)
    # Those that the text doesn't place follow everything else, in their order.
    order = [3, 1, 2] if placed else [1, 2, 3]
    ids = here.locator(".question :is(fieldset, textarea, input[type=checkbox])")
    assert ids.evaluate_all("all => all.map((one) => one.id)") == [
        f"question-{number}" for number in order
    ]
    if system:
        assert follows(page, system, "#question-1")
    if placed:
        expect(here.locator(".content-block")).to_have_text(["Above", "Below"])
        around = here.locator(".content-block, #question-3")
        assert around.evaluate_all("all => all.map((one) => one.id)") == [
            "",
            "question-3",
            "",
        ]
    if slot == "welcome":
        assert follows(page, "#question-2", "#family-shared-computer")
    if slot in ("closing", "additional"):
        pledge(page)
    show(page, page.get_by_label(ASK)).fill("When is choir?")
    pledge(page)
    assert review(page)
    # Each page's section in the form's order; one that has no other is only there now.
    titles = {
        "own_1": ["Our building", *SECTIONS],
        "welcome": ["Welcome", *SECTIONS],
        "closing": [*SECTIONS[:3], "Closing", *SECTIONS[3:]],
    }.get(slot, SECTIONS)
    expect(page.locator(".review-panel h2")).to_have_text(titles)
    panel = page.locator(".review-panel").filter(has=page.locator(".review-questions"))
    expect(panel).to_have_count(1)
    expect(panel.locator("h2")).to_have_text(title)
    shown = panel.locator(".review-questions")
    expect(shown.locator("dt")).to_have_text([VISIT, HOW, ASK])
    expect(shown.locator("dd")).to_have_text(
        ["Not ticked", "No answer", "When is choir?"]
    )
    name = f"Edit questions on {title}" if section else f"Edit {title}"
    page.get_by_role("button", name=name, exact=True).click()
    assert current_page(page) == key
    # The first one on the page, which its text may have put before the others.
    expect(page.locator(f"#question-{order[0]}")).to_be_focused()
    page.locator("[data-step-review]").click()
    submit(page)
    assert sent[0]["questions"] == {"3": "When is choir?"}
    assert not errors


@one_engine
def test_the_boxes_section_and_its_pages_questions_follow_the_page(
    page, component_origin
):
    """ "Cannot attend" stands before the questions of its page, in Review as there."""
    form = asking(*three("own_1", mandatory=False), attend_page="own_1")
    errors = opened(page, component_origin, form)
    show(page, page.locator("#cannot-attend")).check()
    assert follows(page, "#cannot-attend", "#question-1")
    pledge(page)
    assert review(page)
    expect(page.locator(".review-panel h2")).to_have_text(
        ["Attending Mass", "Our building", *SECTIONS]
    )
    assert not errors


@every_engine
def test_a_second_visit_starts_with_the_earlier_answers(page, component_origin):
    """All three kinds; a visit that changes nothing sends them again."""
    sent = []
    earlier = {"1": True, "2": 4, "3": "Two\nlines"}
    form = asking(*three(), earlier=earlier)
    errors = opened(page, component_origin, form, recorder(sent))
    expect(page.get_by_label(VISIT)).to_be_checked()
    expect(page.get_by_role("radio", name="On foot")).to_be_checked()
    expect(page.locator(".question .is-chosen")).to_have_text("On foot")
    expect(page.get_by_label(ASK)).to_have_value("Two\nlines")
    left = TEXT_LIMIT - len(earlier["3"])
    expect(page.locator("#question-3-left")).to_have_text(f"Characters left: {left}")
    pledge(page)
    assert review(page)
    expect(page.locator(".review-questions dd")).to_have_text(
        ["Ticked", "On foot", "Two\nlines"]
    )
    submit(page)
    assert sent[0]["questions"] == earlier
    assert not errors


@every_engine
def test_a_text_says_how_much_is_left_and_takes_no_more(page, component_origin):
    """As it is typed, in the line that also holds the message."""
    errors = opened(page, component_origin, asking(written(3, mandatory=True)))
    text, left = page.get_by_label(ASK), page.locator("#question-3-left")
    expect(left).to_have_text("Characters left: 500")
    text.fill("x" * (TEXT_LIMIT - 1))
    expect(left).to_have_text("Characters left: 1")
    text.press("End")
    page.keyboard.type("yz")
    expect(text).to_have_value("x" * (TEXT_LIMIT - 1) + "y")
    expect(left).to_have_text(FULL)
    # Heard once: the copy that keeps the room is for the eye only.
    expect(text).to_have_accessible_description(FULL)
    text.press("Backspace")
    expect(left).to_have_text("Characters left: 1")
    text.fill("")
    page.get_by_role("button", name="Next", exact=True).click()
    # The message takes the place of the count.
    expect(page.locator("#question-3-inline-error")).to_have_text(WRITE)
    expect(left).to_have_css("visibility", "hidden")
    assert not errors


@every_engine
@pytest.mark.parametrize("size", ["100%", "200%"])
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_a_text_cut_at_the_limit_says_so_and_nothing_moves(
    page, component_origin, width, size
):
    """A longer text put in at once, as a paste does (#4320)."""
    page.set_viewport_size({"width": width, "height": 844})
    # An optional question has no message of its own to keep the room for it.
    errors = opened(page, component_origin, asking(written(3), choice(2, choices=WAYS)))
    page.evaluate("(size) => { document.documentElement.style.fontSize = size; }", size)
    text, left = page.get_by_label(ASK), page.locator("#question-3-left")
    before = places(page)
    text.focus()
    page.keyboard.insert_text("word " * 166)
    expect(text).to_have_value(("word " * 166)[:TEXT_LIMIT])
    expect(left).to_have_text(FULL)
    expect(left).to_be_visible()
    assert places(page) == before
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@one_engine
@pytest.mark.parametrize("number", [2, 3])
def test_a_refusal_goes_to_the_questions_page_and_field(page, component_origin, number):
    """In the field's own line, with a link to it from the list."""
    message = {2: CHOOSE, 3: "Review this answer and its length limit."}[number]
    words = {2: HOW, 3: ASK}[number]

    def refuse(route):
        """Name one question."""
        fields = {f"questions.{number}": message}
        route.fulfill(json={"error": "validation", "fields": fields})

    earlier = {"2": 1, "3": "Hello"}
    form = asking(*three("own_1"), earlier=earlier)
    errors = opened(page, component_origin, form, refuse)
    pledge(page)
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_be_focused()
    assert current_page(page) == "own_1"
    line = page.locator(f"#question-{number}").locator("..")
    expect(line.locator(".family-server-error")).to_have_text(message)
    # The control is described by the server's words, and no two elements share an ID.
    control = page.locator(f"#question-{number}")
    count = "" if number == 2 else " Characters left: 495"
    described = control.evaluate(DESCRIPTION)
    assert described.split() == (count + " " + message).split()
    repeated = (
        "all => all.map((e) => e.id).filter((id, at, ids) => ids.indexOf(id) !== at)"
    )
    assert page.locator("[id]").evaluate_all(repeated) == []
    page.get_by_role("link", name=f"{words} (required): {message}").click()
    field = {2: page.get_by_role("radio", name="By car"), 3: page.get_by_label(ASK)}
    expect(field[number]).to_be_focused()
    # Another answer takes the message away.
    if number == 2:
        page.get_by_role("radio", name="On foot").check()
    else:
        page.keyboard.type("!")
    expect(page.locator(".family-server-error")).to_have_count(0)
    # The form's own message still describes the box afterwards.
    if number == 3:
        field[3].fill("")
        page.get_by_role("button", name="Next", exact=True).click()
        expect(field[3]).to_be_focused()
        assert field[3].evaluate(DESCRIPTION).startswith(WRITE)
        expect(page.locator("[data-nav-error]")).to_be_hidden()
    assert not errors


@one_engine
def test_a_form_whose_questions_changed_opens_again_with_the_new_ones(
    page, component_origin
):
    """The server's ``review_required`` brings a question the page never asked."""
    fresh = asking(written(7, mandatory=True), earlier={"1": True})

    def changed(route):
        """Nothing is saved, and the current form comes back."""
        route.fulfill(json={"error": "review_required", "form": fresh})

    errors = opened(page, component_origin, asking(tick(1)), changed)
    page.get_by_label(VISIT).check()
    pledge(page)
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_be_focused()
    expect(page.get_by_label(VISIT)).to_have_count(0)
    expect(page.locator("#question-7")).to_be_visible()
    assert not advance(page, required=False)
    expect(page.locator("#question-7-inline-error")).to_have_text(WRITE)
    assert not errors


@one_engine
def test_the_check_before_review_opens_a_questions_page(page, component_origin):
    """An answer taken back after its page was passed. The message names the question
    with its own brackets, and without the form's "(required)"."""
    words = "What should we ask (if anything) about Mass (on Sunday)"
    row = written(3, "own_1", mandatory=True, words=words)
    form = asking(row, earlier={"3": "Hello"})
    errors = opened(page, component_origin, form)
    pledge(page)
    assert review(page)
    page.get_by_role("button", name="Edit Our building", exact=True).click()
    text = page.get_by_role("textbox", name=f"{words} (required)", exact=True)
    text.fill("")
    page.locator("[data-step-link]").last.click()
    page.get_by_role("button", name="Next", exact=True).click()
    assert current_page(page) == "own_1"
    expect(text).to_be_focused()
    expect(page.locator("#question-3-inline-error")).to_have_text(WRITE)
    expect(page.locator("[data-nav-error]")).to_have_text(
        f"Please check “{words}” on the “Our building” page."
    )
    assert not errors


@every_engine
@pytest.mark.parametrize("size", [(320, 844), (390, 844), (1366, 768)])
def test_the_longest_words_fit(page, component_origin, axe_source, size):
    """300 characters for a question, 100 for each of ten choices, without a space."""
    page.set_viewport_size({"width": size[0], "height": size[1]})
    long = "W" * 299 + "?"
    choices = [{"id": n, "words": f"{n % 10}" + "W" * 99} for n in range(1, 11)]
    rows = (
        tick(1, words=long),
        choice(2, choices=choices, words=long, mandatory=True),
        choice(4, choices=choices, words=long),
        written(3, words=long),
    )
    errors = opened(page, component_origin, asking(*rows))
    fits = "document.documentElement.scrollWidth <= innerWidth"
    page.locator("#question-4-3").check()
    assert page.evaluate(fits)
    # Nothing sticks out of its panel.
    assert page.locator(".question-panel").evaluate(
        """panel => [...panel.querySelectorAll('*')].every((e) =>
          e.getBoundingClientRect().right <= panel.getBoundingClientRect().right)"""
    )
    page.evaluate(axe_source)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    assert page.evaluate(AXE) == []
    page.locator("#question-2-10").check()
    page.locator("#question-3").fill("m" * TEXT_LIMIT)
    pledge(page)
    assert review(page)
    assert page.evaluate(fits)
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    assert page.evaluate(AXE) == []
    assert not errors


@every_engine
def test_enter_on_the_answer_that_has_focus_says_why_next_stayed(
    page, component_origin
):
    """Focus doesn't move then, so a note for screen readers names the question."""
    form = asking(choice(2, choices=WAYS, mandatory=True))
    errors = opened(page, component_origin, form)
    car = page.get_by_role("radio", name="By car")
    car.focus()
    page.keyboard.press("Enter")
    assert current_page(page) == "intro"
    note = page.locator("[data-nav-error]")
    expect(note).to_have_text(f"Please check “{HOW}”.")
    expect(note).to_have_class("notice notice-danger family-nav-error visually-hidden")
    expect(car).to_be_focused()
    page.keyboard.press("Space")
    expect(note).to_have_text("")
    expect(car).to_have_accessible_description("")
    page.keyboard.press("Enter")
    assert current_page(page) == "own_1"
    assert not errors


@one_engine
def test_two_questions_with_the_same_words_keep_both_in_review(page, component_origin):
    """Each stands over its own answer."""
    rows = (written(1, words="If yes, which?"), written(3, words="If yes, which?"))
    errors = opened(page, component_origin, asking(*rows))
    page.locator("#question-3").fill("Choir")
    pledge(page)
    assert review(page)
    facts = page.locator(".review-questions :is(dt, dd)")
    expect(facts).to_have_text(
        ["If yes, which?", "No answer", "If yes, which?", "Choir"]
    )
    assert not errors


@one_engine
def test_control_characters_are_left_out_of_an_answer(page, component_origin):
    """A paste brings them unseen, and the server refuses them. A word processor's
    line break is one of them, and becomes a real one."""
    sent = []
    row = written(3, mandatory=True)
    errors = opened(page, component_origin, asking(row), recorder(sent))
    text = page.get_by_label(ASK)
    set_text = "(e, text) => { e.value = text; e.dispatchEvent(new Event('input')); }"
    # Alone they are no answer.
    text.evaluate(set_text, "\x01\x0b")
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator("#question-3-inline-error")).to_have_text(WRITE)
    pasted = "Choir\x0bpractice,\x7f\n\tplease\x00"
    text.evaluate(set_text, pasted)
    assert text.evaluate("e => e.value") == pasted
    pledge(page)
    assert review(page)
    submit(page)
    assert sent[0]["questions"] == {"3": "Choir\npractice,\n\tplease"}
    assert validate_question_answers(sent[0]["questions"], [row])[1] == {}
    assert not errors


@one_engine
def test_control_characters_are_left_out_of_the_note(page, component_origin):
    """Additional information follows the same rule (#3986)."""
    sent = []
    errors = opened(page, component_origin, asking(), recorder(sent))
    note = page.locator("#additional-information")
    pasted = "We moved.\x0bPlease\x01 call\tsoon.\x7f"
    note.evaluate(
        "(e, text) => { e.value = text; e.dispatchEvent(new Event('input')); }", pasted
    )
    assert note.evaluate("e => e.value") == pasted
    pledge(page)
    assert review(page)
    submit(page)
    plain = "We moved.\nPlease call\tsoon."
    assert sent[0]["additional_information"] == plain
    assert clean_text(plain, 100) == plain and clean_text(pasted, 100) is None
    assert not errors


@every_engine
def test_emoji_and_line_breaks_fill_a_text_to_its_limit(page, component_origin):
    """What the form lets through, the server takes, unchanged."""
    sent = []
    row = written(3, mandatory=True)
    errors = opened(page, component_origin, asking(row), recorder(sent))
    text, left = page.get_by_label(ASK), page.locator("#question-3-left")
    # A line break counts as one, an emoji as two.
    full = "x" * (TEXT_LIMIT - 5) + "\n\n\U0001f64f"
    text.fill(full)
    expect(left).to_have_text("Characters left: 1")
    text.press("ControlOrMeta+End")
    # Another one doesn't fit, and must not be cut in half.
    page.keyboard.insert_text("\U0001f64f")
    assert text.input_value() == full
    page.keyboard.insert_text("!")
    expect(left).to_have_text(FULL)
    pledge(page)
    assert review(page)
    submit(page)
    assert sent[0]["questions"] == {"3": full + "!"}
    stored, refused = validate_question_answers(sent[0]["questions"], [row])
    assert (stored, refused) == ({"3": full + "!"}, {})
    assert not errors


@every_engine
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_text_twice_the_size_fits_and_nothing_moves(page, component_origin, width):
    """The three kinds, their messages, and Review."""
    page.set_viewport_size({"width": width, "height": 844})
    form = asking(*three(), choice(4, choices=WAYS))
    errors = opened(page, component_origin, form)
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    fits = "document.documentElement.scrollWidth <= innerWidth"
    inside = """panel => [...panel.querySelectorAll('*')].every((e) =>
      e.getBoundingClientRect().right <= panel.getBoundingClientRect().right)"""
    before = places(page)
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator("#question-2-inline-error")).to_be_visible()
    expect(page.locator("#question-3-inline-error")).to_be_visible()
    page.locator("#question-4-1").check()
    assert places(page) == before
    assert page.evaluate(fits)
    assert page.locator(".question-panel").evaluate(inside)
    page.locator("#question-2-1").check()
    page.get_by_label(ASK).fill("When is choir?")
    pledge(page)
    assert review(page)
    assert page.evaluate(fits)
    panel = page.locator(".review-panel").filter(has=page.locator(".review-questions"))
    assert panel.evaluate(inside)
    assert not errors


@one_engine
def test_a_form_without_questions_is_as_it_was(page, component_origin):
    """No question, no section, and the whole body of its Submit as it was."""
    form, bodies = boxes_form(), []

    def keep(route):
        """The whole body of a Submit."""
        bodies.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    errors = opened(page, component_origin, form, keep)
    pledge(page)
    assert review(page)
    expect(page.locator(".question, .review-questions")).to_have_count(0)
    expect(page.locator(".review-panel h2")).to_have_text(SECTIONS)
    submit(page)

    def values(fields):
        """The values that the form was drawn with."""
        return {field["name"]: field["value"] for field in fields}

    people = {"proposed_members": {}}
    assert bodies == [
        {
            "baseline": form["baseline"],
            "answers": {
                "family": values(form["household"]["fields"]),
                "members": {"3": values(form["members"][0]["fields"])},
                "proposed_members": {},
                "additional_information": "",
                "ministries": people | {"members": {"3": {"join": [], "leave": []}}},
                "cannot_attend": False,
                "service": people | {"members": {"3": {"cannot_serve": False}}},
                "financial": {
                    "annual_pledge": "0",
                    "frequency": "",
                    "shares": {},
                    "cannot_give": False,
                },
            },
            "card_answers": {
                "members": {"3": "ok"},
                "ministries": {"3": "ok"},
                "household": "ok",
            },
        }
    ]
    assert not errors
