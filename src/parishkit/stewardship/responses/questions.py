"""A Family's answers to the parish's own questions (#1063).

In a response they are under ``questions``, by the question's ID: ``true`` for a
ticked box, a choice's ID, or the text::

    {"3": 2, "4": true, "5": "Ann knows the way"}

A question without an answer has no key, so an unticked box hasn't either: it can't
tell No from no answer. The section is there exactly when the campaign asks a
question. SQL checks it again (``stewardship_question_answers_guard_v1``, 0279).

An answer is a person's own words. No error here holds one.
"""

from parishkit.stewardship.campaigns.family_pages import title_seen
from parishkit.stewardship.campaigns.family_questions import CHOICE, TEXT, TICK

from .census import clean_text

TEXT_LIMIT = 500
WRONG = {
    TICK: "Review this answer.",
    CHOICE: "Choose an answer.",
    TEXT: "Review this answer and its length limit.",
}
MISSING = {CHOICE: "Choose an answer.", TEXT: "Write an answer."}


def answer_to(question, value):
    """What to store for ``value``, or None when it is no answer: an unticked box, or
    a text of nothing that is seen. ValueError when the question doesn't take it."""
    kind = question["kind"]
    if kind == TICK and type(value) is bool:
        return value or None
    if (
        kind == CHOICE
        and type(value) is int
        and value in {choice["id"] for choice in question["choices"]}
    ):
        return value
    if kind == TEXT:
        text = clean_text(value, TEXT_LIMIT)
        if text is not None:
            # A line end between characters that draw nothing isn't seen either.
            return text if title_seen("".join(text.split())) else None
    raise ValueError("The question does not take this answer.")


def validate_question_answers(payload, questions):
    """``(answers, errors)``: the section to store, and a message by each path."""
    if type(payload) is not dict or not payload.keys() <= {
        str(question["id"]) for question in questions
    }:
        return {}, {"questions": "Review the answers to the parish's questions."}
    answers, errors = {}, {}
    for question in questions:
        key, kind = str(question["id"]), question["kind"]
        try:
            value = answer_to(question, payload[key]) if key in payload else None
        except ValueError:
            errors[f"questions.{key}"] = WRONG[kind]
            continue
        if value is not None:
            answers[key] = value
        elif question["mandatory"]:
            errors[f"questions.{key}"] = MISSING[kind]
    return answers, errors


def drawn_questions(questions, prior, *, closing):
    """Each question for the browser, with the Family's last answer if it still has one.

    A choice that was removed since is no answer. Without a ``closing`` page in this
    form, whose only words had no value now, its questions are on Welcome.
    """
    earlier = (prior.answers.get("questions") if prior else None) or {}
    drawn = []
    for question in questions:
        row = {
            key: question[key] for key in ("id", "page", "kind", "words", "mandatory")
        }
        if row["page"] == "closing" and not closing:
            row["page"] = "welcome"
        if row["kind"] == CHOICE:
            row["choices"] = question["choices"]
        if row["kind"] == TEXT:
            row["max_length"] = TEXT_LIMIT
        try:
            answer = answer_to(question, earlier.get(str(row["id"])))
        except ValueError:
            answer = None
        if answer is not None:
            row["answer"] = answer
        drawn.append(row)
    return drawn


def answer_words(question, value):
    """The answer ``value`` to ``question`` in words; None, a missing key, is none.

    An unticked box can't tell No from no answer, so it is only "Not ticked". A choice
    may be gone when the question's words are later ones than the answer.
    """
    if question["kind"] == TICK:
        return "Ticked" if value else "Not ticked"
    if value is None:
        return "No answer"
    if question["kind"] == CHOICE:
        words = {choice["id"]: choice["words"] for choice in question["choices"]}
        return words.get(value, "A choice since removed")
    return value
