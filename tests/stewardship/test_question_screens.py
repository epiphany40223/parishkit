"""The parish's own questions on the Admin pages (#1063), without a database.

The stored rule and the form's side are in ``test_family_questions.py``, the requests in
``database/test_question_editor_postgresql.py`` and the tab in
``browser/test_question_editor.py``.
"""

from uuid import uuid4

import pytest
from django.contrib.staticfiles import finders
from django.http import QueryDict

from parishkit.stewardship.accounts.campaign_forms import HOLDS_QUESTION, initial_fields
from parishkit.stewardship.accounts.content_forms import ContentForm, sample_render
from parishkit.stewardship.accounts.form_parts import page_parts
from parishkit.stewardship.accounts.page_order import NAMES, page_list
from parishkit.stewardship.accounts.page_questions import (
    FEW_CHOICES,
    MANY_CHOICES,
    NO_CHOICE,
    NO_WORDS,
    PLAIN,
    SAME_CHOICE,
    QuestionsRefused,
    held,
    posted_questions,
    question_changes,
    question_fields,
    refused_summary,
)
from parishkit.stewardship.campaigns.family_pages import KEY, QUESTIONS, own_pages
from parishkit.stewardship.campaigns.family_questions import keeps_ids, validate
from parishkit.stewardship.web.refusals import UserFacingError, UserFacingStale

from .content_factory import content
from .family_pages_cases import THREE, asked, choice, tick, written
from .test_campaign_forms import form_for
from .test_page_boxes import EVERY, listed, offered, rows_of

ASKS = EVERY | {QUESTIONS: THREE}


def draw(values, spare=()):
    """The fields that the tab posts as it is drawn. ``spare`` are the words of the
    new questions typed in it, each on Welcome, of the kind Choose one with two
    choices."""
    drawn, data = listed(values)["questions"], QueryDict(mutable=True)
    for row, _name in drawn["rows"]:
        start = f"q{row.key}-"
        data.appendlist("question", str(row.key))
        data[f"{start}words"], data[f"{start}page"] = row.words, row.page
        if row.mandatory:
            data[f"{start}mandatory"] = "on"
        for one in row.choices:
            data.appendlist(f"{start}choice", str(one.key))
            data[f"{start}c{one.key}"] = one.words
    for number, words in enumerate((*spare, "")):
        key = drawn["spare"].key + number
        data.appendlist("question", str(key))
        data.update({f"q{key}-kind": "choice", f"q{key}-words": words})
        data[f"q{key}-page"] = "welcome"
        for one in drawn["spare"].choices:
            data.appendlist(f"q{key}-choice", str(one.key))
            text = f"Way {one.key}" if words and one.key < 3 else ""
            data[f"q{key}-c{one.key}"] = text
    return data


def stored(values, change=None, *, spare=(), locked=False):
    """The value that a Save with this ``change`` of the drawn fields makes. Each is
    one that Python accepts, and gives no ID twice."""
    data = draw(values, spare)
    for name, value in (change or {}).items():
        if isinstance(value, list):
            data.setlist(name, value)
        elif value is None:
            data.pop(name, None)
        else:
            data[name] = value
    value = posted_questions(data, values, offered(values), locked=locked)
    if value is not None:
        validate(values | {QUESTIONS: value})
        assert keeps_ids(values.get(QUESTIONS), value)
    names, many = question_fields(data)
    assert set(data) <= names
    assert {name for name in data if len(data.getlist(name)) > 1} <= many
    return value


def refusals(values, change=None, **options):
    """What a refused Save says, by the field."""
    with pytest.raises(QuestionsRefused) as refused:
        stored(values, change, **options)
    rows = refused.value.rows
    assert {error["field_id"] for error in refused_summary(rows)}
    return {
        f"q{row.key}-{name}": message
        for row in rows
        for name, message in row.errors.items()
    }


def test_the_tab_as_drawn_changes_nothing():
    """The empty spare row is no question, and a request without the fields, as an
    older page sends, keeps them too."""
    assert stored(EVERY) is None
    assert stored(ASKS) == THREE
    gone = EVERY | {QUESTIONS: asked(last=4)}
    assert stored(gone) == asked(last=4)
    assert posted_questions(QueryDict("page=closing"), ASKS, [], locked=True) == THREE


def test_a_new_question_takes_an_id_that_was_never_given():
    """Whatever number its row had on the page; its choices count from 1."""
    first = {"id": 1, "words": "Way 1"}
    ways = {"last_choice_id": 2, "choices": [first, {"id": 2, "words": "Way 2"}]}
    new = choice(1, words="How?") | ways
    assert stored(EVERY, spare=["How?"]) == asked(new)
    gone = EVERY | {QUESTIONS: asked(last=4)}
    value = stored(gone, spare=["How?", "", "Why?"])
    assert value == asked(new | {"id": 5}, new | {"id": 6, "words": "Why?"})
    box = {"q5-kind": "tick", "q5-mandatory": "on", "q5-page": "own_1"}
    assert stored(gone, box | {"q5-words": "A visit"}) == asked(
        tick(5, "own_1", words="A visit")
    )
    text = {"q5-kind": "text", "q5-mandatory": "on", "q5-words": "  What\r\n now? "}
    assert stored(gone, text) == asked(written(5, words="What now?", mandatory=True))


def test_words_page_mandatory_and_order_change_in_place():
    """The kind can't: the server reads it from what is saved."""
    change = {"q1-words": "Yes!", "q2-page": "own_1", "q2-mandatory": None}
    value = stored(ASKS, change | {"question": ["3", "1", "2", "4"], "q1-kind": "text"})
    assert value == asked(
        written(3, mandatory=True), tick(1, words="Yes!"), choice(2, page="own_1")
    )
    # A tick box can't be mandatory, whatever a request says.
    assert stored(ASKS, {"q1-mandatory": "on"}) == THREE


def test_choices_are_added_reworded_moved_and_deleted():
    """A new choice never takes a deleted one's ID."""
    ways = {"q2-c1": "By car", "q2-c3": "On foot", "q2-drop": ["2"]}
    order = {"q2-choice": ["3", "2", "1", *map(str, range(4, 11))]}
    [_, after, _] = stored(ASKS, ways | order)["questions"]
    assert after["last_choice_id"] == 3
    assert [(c["id"], c["words"]) for c in after["choices"]] == [
        (3, "On foot"),
        (1, "By car"),
    ]


def test_a_deleted_question_goes_and_a_deleted_new_one_never_was():
    """A saved row that is only missing is a page that isn't complete."""
    assert stored(ASKS, {"question_drop": ["1", "3"]}) == asked(
        choice(2, mandatory=True), last=3
    )
    assert stored(ASKS, {"question_drop": ["1", "2", "3"]}) == asked(last=3)
    without = dict.fromkeys(("q4-kind", "q4-words", "q4-page", "q4-choice"))
    without |= {f"q4-c{number}": None for number in range(1, 11)}
    assert stored(ASKS, without) == THREE


@pytest.mark.parametrize(
    "change",
    [
        {"question": ["1", "2"]},
        {"question": ["1", "2", "3", "3"]},
        {"question": ["1", "2", "3", "x"]},
        {"question": ["1", "2", "3", "0"]},
        {"question": None},
        {"q2-choice": ["1"]},
        {"q2-choice": ["1", "2", "2"]},
        {"q2-page": "review"},
        {"q2-page": "member_census"},
        {"q2-page": None},
        {"q4-kind": "number"},
    ],
)
def test_a_list_that_the_tab_did_not_draw_is_refused(change):
    """Never read as a deletion."""
    with pytest.raises(UserFacingError):
        stored(ASKS, change)


def test_an_id_that_was_deleted_is_no_new_row():
    """A page drawn before the deletion can't bring it back."""
    values = EVERY | {QUESTIONS: asked(tick(1), last=3)}
    with pytest.raises(UserFacingError):
        stored(values, {"question": ["1", "2"]})


def test_questions_are_locked_with_the_boxes():
    """Once the campaign is scheduled or live."""
    with pytest.raises(UserFacingStale):
        stored(ASKS, locked=True)
    assert listed(ASKS, locked=True)["questions"]["locked"]
    ended = page_list(ASKS, rows_of(ASKS), movable=False)
    assert ended["questions"]["locked"]


def test_ten_questions_are_the_most():
    """The list says what many cost from the fifth on."""
    ten = EVERY | {QUESTIONS: asked(*(tick(number) for number in range(1, 11)))}
    assert listed(ten)["questions"]["is_full"]
    with pytest.raises(UserFacingError, match="10 questions"):
        stored(ten, spare=["One more"])
    swapped = stored(ten, {"question_drop": ["1"]}, spare=["One more"])
    assert len(swapped["questions"]) == 10
    for number, many in ((4, False), (5, True)):
        some = asked(*(tick(each) for each in range(1, number + 1)))
        assert listed(EVERY | {QUESTIONS: some})["questions"]["is_many"] is many


@pytest.mark.parametrize(
    ("change", "field", "message"),
    [
        ({"q1-words": " \n "}, "q1-words", NO_WORDS),
        ({"q1-words": "\u200b"}, "q1-words", NO_WORDS),
        ({"q1-words": "{{ family_name }}"}, "q1-words", PLAIN),
        ({"q1-words": "a\x07b"}, "q1-words", PLAIN),
        ({"q1-words": "x" * 301}, "q1-words", "Use at most 300 characters."),
        ({"q2-c1": "x" * 101}, "q2-choices", "Use at most 100 characters."),
        ({"q2-c1": ""}, "q2-choices", NO_CHOICE),
        ({"q2-c1": "WAY  2"}, "q2-choices", SAME_CHOICE),
        ({"q2-c3": "way 1"}, "q2-choices", SAME_CHOICE),
        ({"q2-drop": ["1"]}, "q2-choices", FEW_CHOICES),
        ({"q2-drop": ["1", "2"]}, "q2-choices", FEW_CHOICES),
        ({"q4-kind": "text"}, "q4-words", NO_WORDS),
        ({"q4-page": "own_1"}, "q4-words", NO_WORDS),
        ({"q4-c1": "Yes"}, "q4-words", NO_WORDS),
        ({"q4-words": "How?"}, "q4-choices", FEW_CHOICES),
    ],
)
def test_what_a_question_lacks_is_said_at_its_field(change, field, message):
    """A new row counts once anything in it was typed or chosen."""
    assert str(refusals(ASKS, change)[field]) == message


def test_a_question_with_ten_choices_can_get_others():
    """All its saved choices may be deleted, and two new ones have a place. An
    eleventh, which only a posted form can have, is refused."""
    ten = EVERY | {QUESTIONS: asked(choice(1, *range(1, 11)))}
    nine = {"q1-drop": [str(number) for number in range(2, 11)]}
    assert listed(ten)["questions"]["rows"][0][0].is_full
    with pytest.raises(QuestionsRefused) as refused:
        stored(ten, nine)
    (error,) = refused_summary(refused.value.rows)
    assert error["field_id"] == "q1-c11"
    changed = stored(ten, nine | {"q1-c11": "By tram"})["questions"][0]
    assert [one["id"] for one in changed["choices"]] == [1, 11]
    assert str(refusals(ten, {"q1-c11": "By tram"})["q1-choices"]) == MANY_CHOICES


def test_a_reworded_choice_says_what_becomes_of_answers():
    """A Family's answer in Testing follows the choice, not its words."""
    after = choice(1)
    after["choices"] = [{"id": 1, "words": "On foot"}, after["choices"][1]]
    lines, _, _ = said(asked(choice(1)), asked(after))
    assert lines == (
        "In “How do you come to Mass?”, the choice “Way 1” now reads “On foot”. An "
        "answer given in Testing now shows the new words."
    )


def test_the_summary_leads_to_each_field():
    """By the question's place in the list, without the deleted ones."""
    change = {"question_drop": ["1"], "q2-c2": "", "q3-words": ""}
    with pytest.raises(QuestionsRefused) as refused:
        stored(ASKS, change)
    assert refused_summary(refused.value.rows) == [
        {"field_id": "q2-c2", "message": f"Question 1: {NO_CHOICE}"},
        {"field_id": "q3-words", "message": f"Question 2: {NO_WORDS}"},
    ]


def test_a_page_with_a_question_cant_be_deleted():
    """Its row says why, in words that fit what can still be done."""
    value = asked(written(1, "own_1"), tick(2, "closing"), tick(3, "closing"))
    values = EVERY | {QUESTIONS: value}
    rows = {row["key"]: row for row in listed(values)["rows"]}
    assert not rows["own_1"]["deletable"] and not rows["closing"]["deletable"]
    assert "“What should we ask?” is on this page" in rows["own_1"]["required"]
    assert "2 of your questions" in rows["closing"]["required"]
    assert "can't change once" in held(values, "own_1", locked=True)
    assert held(values, "census", locked=False) is None
    both = values | {"family_boxes": {"off": [], "attend_page": "own_1"}}
    why = held(both, "own_1", locked=False)
    assert "Cannot attend Mass" in why and "What should we ask?" in why


def test_settings_keep_the_page_that_holds_a_question():
    """What asks for the page can't be switched off while a question is on it."""
    values = EVERY | {QUESTIONS: asked(tick(1, "additional")), KEY: EVERY[KEY]}
    data = initial_fields(values, digest="d" * 64)
    name = "additional_information"
    form = form_for(data, previous=values)
    form.is_valid()
    assert name not in form.errors
    form = form_for(data | {name: False}, previous=values)
    assert form.errors[name] == [HOLDS_QUESTION]


def said(before, after, **options):
    """A change's review, its words as text."""
    old, new = EVERY | {QUESTIONS: before}, EVERY | {QUESTIONS: after}
    names = NAMES | own_pages(EVERY)
    review = question_changes(old, new, names, **options)
    lines = "\n".join(map(str, review["lines"]))
    return lines, "\n".join(map(str, review["warnings"])), review["samples"]


def test_a_review_says_each_change_in_words():
    """And shows only the questions that are new or changed."""
    lines, warnings, samples = said(None, THREE)
    assert "New on “Welcome”: “I want a visit”." in lines
    assert "Privacy policy now says" in lines and "choose Form part" in lines
    assert not warnings and samples == THREE["questions"]
    other = choice(2, 1, 3, words="How now?", page="own_1")
    lines, _, samples = said(
        THREE, asked(other, tick(1), last=3), left={"question_2", "question_3"}
    )
    for words in (
        "“How do you come to Mass?” now reads “How now?”. An answer given in Testing",
        "“How now?” goes from “Welcome” to",
        "“How now?” is optional.",
        "“How now?” has a new choice: “Way 3”.",
        "“How now?” loses the choice “Way 2”.",
        "“What should we ask?” is deleted.",
        "The questions are in a new order.",
    ):
        assert words in lines
    assert lines.count("It is also taken out of the text of “Welcome”.") == 2
    assert "Privacy" not in lines and "choose Form part" not in lines
    assert samples == [other]
    lines, _, _ = said(asked(tick(1)), asked(last=1))
    assert "no longer says" in lines
    lines, _, _ = said(asked(choice(1)), asked(choice(1, 2, 1)))
    assert lines == "The choices of “How do you come to Mass?” are in a new order."
    lines, _, _ = said(asked(written(1)), asked(written(1, mandatory=True)))
    assert "nor can Staff who fill in the form for it" in lines


def test_equal_questions_and_many_questions_are_warned_of():
    """Neither is refused."""
    _, warnings, _ = said(None, asked(tick(1), written(2, words="i want a VISIT")))
    assert "Two questions have the same words" in warnings
    five = asked(*(tick(number, words=f"Q{number}") for number in range(1, 6)))
    _, warnings, _ = said(None, five)
    assert warnings.startswith("You have 5 questions; 10 is the most.")
    _, warnings, _ = said(five, five | {"questions": five["questions"][::-1]})
    assert not warnings


def test_a_question_is_a_form_part_of_its_page():
    """With a picture of its kind and its own words, and on no other page."""
    values = ASKS | {QUESTIONS: asked(*THREE["questions"], tick(4, words="x" * 90))}
    parts = page_parts("welcome", values)
    assert [part.name for part in parts] == [
        "mass",
        *(f"question_{n}" for n in range(1, 5)),
    ]
    assert parts[1].spoken == "Form part: “I want a visit”"
    # The whole of it: the tool cuts what it shows.
    assert parts[4].label == f"“{'x' * 90}”"
    for part in parts:
        assert finders.find(f"stewardship/form-parts/{part.file}.svg")
    assert page_parts("closing", values) == ()
    text = "<p>a</p><p>{{ part.question_2 }}</p><p>b</p>"
    value = content(str(uuid4()), slot="welcome", html=text)["values"]
    html = sample_render(value, parish={"name": "Parish"}, campaign=values)["html"]
    assert html.index("<p>a") < html.index("How do you come") < html.index("<p>b")
    assert html.index("<p>b") < html.index("I want a visit")


@pytest.mark.parametrize(
    ("slot", "part", "message"),
    [
        ("welcome", "question_1", None),
        ("own_1", "question_1", "can't be used in this text"),
        ("welcome", "question_9", "isn't a form part"),
    ],
)
def test_a_text_places_only_its_own_pages_questions(slot, part, message):
    """The editor says which mistake it is."""
    data = {"base_digest": "0" * 64, "html": f"<p>a</p><p>{{{{ part.{part} }}}}</p>"}
    form = ContentForm(data | {"subject": ""}, kind="page", slot=slot, campaign=ASKS)
    assert form.is_valid() is (message is None)
    assert message is None or any(message in each for each in form.errors["html"])
