"""The parish's own questions and the answers to them (#1063), without a database.

``database/test_family_questions_postgresql.py`` has SQL's side, the installer and real
Submits, and ``test_stale_submit.py`` the forms that are out of date.
"""

from types import SimpleNamespace

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.content_trust import (
    records_of,
    trusted_content,
)
from parishkit.stewardship.campaigns.configuration import (
    campaign_values,
    validate_campaign_change,
)
from parishkit.stewardship.campaigns.family_pages import PARTS, parts, questions
from parishkit.stewardship.campaigns.family_questions import KEY
from parishkit.stewardship.responses import inputs
from parishkit.stewardship.responses.answers import InvalidAnswers
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.responses.questions import answer_words, drawn_questions

from . import campaign_factory
from .configuration_factory import configuration_version
from .content_factory import content_document
from .family_pages_cases import (
    ANSWERS,
    ONE,
    QUESTION_CHANGES,
    THREE,
    WRONG,
    asked,
    boxes,
    choice,
    tick,
    written,
)
from .test_family_boxes import WORDS, designed
from .test_financial_answers import CHECK
from .test_response_answers import answers, validate  # noqa: F401


def part(number):
    """The paragraph that places a question."""
    return f"<p>{{{{ part.question_{number} }}}}</p>"


def allowed(before, after, others):
    """Python's answer to one change, by the checks every change passes."""
    row = campaign_factory.campaign(**others)
    if "financial" in row["values"]["modules"]:
        row["values"] |= {
            "financial": campaign_factory.financial(),
            "share_options": [{"id": CHECK, "label": "Check", "free_text": False}],
        }
    campaign_values(row["values"])

    def document(value):
        """The campaign with this value, None for none."""
        values = row["values"] | ({} if value is None else {KEY: value})
        return {"sections": {"campaigns": [row | {"values": values}]}}

    try:
        campaign_values(document(after)["sections"]["campaigns"][0]["values"])
        validate_campaign_change(document(before), document(after))
    except ConfigError:
        return False
    return True


@pytest.mark.parametrize(("before", "after", "others", "expected"), QUESTION_CHANGES)
def test_which_changes_of_the_questions_are_allowed(before, after, others, expected):
    """The stored form, the page and the IDs; SQL answers the same list."""
    assert allowed(before, after, others) is expected


def test_a_null_is_no_value():
    """The key without a value isn't the form of a campaign without questions."""
    with pytest.raises(ConfigError):
        campaign_values(campaign_factory.campaign(**{KEY: None})["values"])


def test_a_campaign_without_questions_is_as_it_was():
    """Its parts and its digest, also once its last question was deleted. Each thing
    about a question changes the digest, so that no open form looks up to date."""
    values = campaign_factory.campaign()["values"]
    before = definition_digest(values)
    none = values | {KEY: asked(last=3)}
    assert questions(values) == () and questions(none) == []
    assert parts(values) == parts(none) == PARTS
    assert definition_digest(none) == before
    how = choice(2)
    designs = [
        asked(tick(1), how),
        asked(how, tick(1)),
        asked(tick(1), how | {"mandatory": True}),
        asked(tick(1), how | {"words": "How?"}),
        asked(tick(1), how | {"page": "closing"}),
        asked(tick(1), choice(2, 2, 1)),
        asked(tick(1), choice(2, 1, 3)),
        asked(tick(1), how | {"choices": [{"id": n, "words": "x"} for n in (1, 2)]}),
        asked(tick(1)),
        asked(written(1)),
    ]
    digests = {definition_digest(values | {KEY: value}) for value in designs}
    assert len({before, *digests}) == len(designs) + 1


def test_a_new_limit_of_the_answers_changes_the_digest(monkeypatch):
    """The form draws it, so an open form is out of date; without a question, not."""
    plain = campaign_factory.campaign()["values"]
    designs = plain, plain | {KEY: asked(last=1)}, plain | {KEY: asked(tick(1))}
    before = [definition_digest(values) for values in designs]
    monkeypatch.setattr(inputs, "TEXT_LIMIT", 400)
    after = [definition_digest(values) for values in designs]
    assert [old == new for old, new in zip(before, after, strict=True)] == [
        True,
        True,
        False,
    ]


def test_a_text_places_each_question_once_and_on_its_page_only():
    """Beside the system's own parts, of which one may stand on the same page."""
    values = {
        KEY: asked(tick(1), tick(2, "census"), tick(12, "own_1")),
        "family_boxes": boxes(page="own_1"),
    }
    placed = parts(values)
    assert placed["welcome"] == {"question_1"}
    assert placed["census"] == {"system", "question_2"}
    assert placed["own_1"] == {"mass", "question_12"}

    def check(value, *texts):
        """Build the configuration with these questions and page texts."""
        document = designed(None, *texts)
        document["sections"]["campaigns"][0]["values"][KEY] = value
        configuration_version(document)

    there = asked(tick(1, "census"), tick(2, "closing"))
    closing = ("closing", WORDS + part(2))
    check(there, ("census", WORDS + part(1)), closing)
    check(there, ("census", WORDS), ("closing", WORDS))
    for census in (part(1) * 2, part(2), part(3), f"<ul><li>{part(1)}</li></ul>"):
        with pytest.raises(ConfigError):
            check(there, ("census", WORDS + census), closing)


def test_a_question_is_only_on_a_closing_page_with_words():
    """Without any, the form has no such page."""
    for texts in ((), (("closing", part(1)),), (("closing", "<p></p>"),)):
        document = designed(None, *texts)
        document["sections"]["campaigns"][0]["values"][KEY] = asked(tick(1, "closing"))
        with pytest.raises(ConfigError):
            configuration_version(document)


@pytest.mark.parametrize("after", [asked(tick(1, "additional")), asked(last=1)])
def test_a_question_that_moves_or_goes_leaves_no_place_behind(after):
    """An applied text named it; that goes in the change that moves it. The text is
    carried unchanged, so only the check of trusted texts can refuse it."""
    document = content_document()
    values = document["sections"]["campaigns"][0]["values"]
    record = document["sections"]["content"][0]["values"]
    record["html"] = "<p>Hi</p>" + part(1)
    values[KEY] = asked(tick(1))
    configuration_version(document)
    values[KEY] = after
    with trusted_content(records_of(document)), pytest.raises(ConfigError):
        configuration_version(document)
    record["html"] = "<p>Hi</p>"
    with trusted_content(records_of(document)):
        configuration_version(document)


@pytest.mark.parametrize(("question", "given", "stored"), ANSWERS)
@pytest.mark.parametrize("mandatory", [False, True])
def test_which_answers_a_question_takes(answers, question, given, stored, mandatory):  # noqa: F811
    """Stored as written here; SQL answers the same list. No error holds the answer."""
    if mandatory and question["kind"] == "tick":
        return
    question = question | {"mandatory": mandatory}
    answers["questions"] = {"5": given}
    if stored is WRONG or (mandatory and stored is None):
        with pytest.raises(InvalidAnswers) as caught:
            validate(answers, questions=[question])
        assert caught.value.fields.keys() == {"questions.5"}
        assert caught.value.fields["questions.5"] in {
            "Review this answer.",
            "Choose an answer.",
            "Write an answer.",
            "Review this answer and its length limit.",
        }
    else:
        result = validate(answers, questions=[question])["questions"]
        assert result == ({} if stored is None else {"5": stored})
        assert [type(value) for value in result.values()] in ([], [type(stored)])


def test_the_section_is_there_exactly_with_questions(answers):  # noqa: F811
    """A campaign without any stores what it did, and refuses the section."""
    plain = validate(answers)
    assert "questions" not in plain
    assert validate(answers, questions=[tick(1)]) == plain | {"questions": {}}
    with pytest.raises(InvalidAnswers) as caught:
        validate(answers, questions=[tick(1), written(2, mandatory=True)])
    assert caught.value.fields == {"questions.2": "Write an answer."}
    for wrong in ({"2": True}, {"01": True}, {"private": "x"}, [], None, "private"):
        answers["questions"] = wrong
        with pytest.raises(InvalidAnswers) as caught:
            validate(answers, questions=[tick(1)])
        assert caught.value.fields == {
            "questions": "Review the answers to the parish's questions."
        }
    answers["questions"] = {}
    with pytest.raises(InvalidAnswers) as caught:
        validate(answers)
    assert caught.value.fields.keys() == {"form"}


def test_what_the_form_gets_of_each_question():
    """In the parish's order, with the last answer where the question still has it."""
    rows = [written(3), tick(1), choice(2, 1, 2, page="closing")]

    def drawn(earlier, closing=True):
        """The form's part after these answers, None for no response."""
        prior = None if earlier is None else SimpleNamespace(answers=earlier)
        return drawn_questions(rows, prior, closing=closing)

    bare = drawn(None)
    assert bare == [
        written(3) | {"max_length": 500},
        tick(1),
        {k: v for k, v in rows[2].items() if k != "last_choice_id"},
    ]
    given = {"1": True, "2": 2, "3": "Ann"}
    after = drawn({"questions": given | {"9": True}})
    assert [row.pop("answer") for row in after] == ["Ann", True, 2]
    assert after == bare
    # A response from before the questions, and answers they don't take any more.
    assert drawn({}) == bare
    assert drawn({"questions": {"2": 5, "1": "x", "3": 1}}) == bare
    # Without a Closing page in this form, its question is still asked.
    assert [row["page"] for row in drawn(None, closing=False)] == ["welcome"] * 3


def test_the_three_kinds_stand_beside_pages_and_boxes():
    """All the design's values together."""
    values = campaign_factory.campaign(
        family_pages=ONE, family_boxes=boxes("cannot_give"), **{KEY: THREE}
    )
    campaign_values(values["values"])


def test_an_answer_in_words():
    """What a file says of each kind, also of a missing key and of a choice that the
    question no longer has."""
    how = choice(2, 1, 3)
    said = [
        answer_words(question, value)
        for question, value in (
            (tick(1), True),
            (tick(1), None),
            (how, 3),
            (how, 2),
            (how, None),
            (written(3), "Ann knows"),
            (written(3), None),
        )
    ]
    assert said == [
        "Ticked",
        "Not ticked",
        "Way 3",
        "A choice since removed",
        "No answer",
        "Ann knows",
        "No answer",
    ]
