"""The parish's own questions on the Family form (#1063).

The campaign value ``family_questions`` (the Family page designer's spec, "Own
questions" and "Stored design")::

    {"last_id": 4,
     "questions": [{"id": 3, "page": "welcome", "kind": "choice",
                    "words": "How do you come to Mass?", "mandatory": true,
                    "last_choice_id": 2,
                    "choices": [{"id": 1, "words": "By car"},
                                {"id": 2, "words": "On foot"}]}]}

The questions and the choices are in the parish's order. A question's ``page`` is the
slot of that page's text, which may place it as the form part ``question_<id>``
(``family_pages.parts``). Only the kind ``choice`` has the last two keys. A campaign
that never had a question has no such value.

Each ID is never given again, so that no answer can pass to another question or
choice: ``last_id`` and ``last_choice_id`` are the highest ones ever given, and stay
when the last one goes. The value is locked at go-live, since it isn't among the
settings that ``admission`` names as editable.

SQL's twin is ``stewardship_family_design_v1`` with the functions it calls (migration
0279); one list of cases tests both. The answers are in ``responses/questions.py``.
"""

from parishkit.stewardship.schema_primitives import invalid

from .family_pages import LAST_ID_LIMIT, QUESTIONS, plain_words, shown_slots

KEY = QUESTIONS
# Each question makes the form longer for every Family.
LIMIT = 10
FEWEST_CHOICES, MOST_CHOICES = 2, 10
WORDS_LIMIT, CHOICE_LIMIT = 300, 100
TICK, CHOICE, TEXT = "tick", "choice", "text"
# The keys of the value, of each question, of a Choose one beside them, and of each
# choice. The campaign setup file's test holds its writer to them.
KEYS = frozenset({"last_id", "questions"})
QUESTION_KEYS = frozenset({"id", "page", "kind", "words", "mandatory"})
CHOOSE_KEYS = frozenset({"last_choice_id", "choices"})
CHOICE_KEYS = frozenset({"id", "words"})
_NONE = {"last_id": 0, "questions": []}


def _ids(rows, last):
    """Refuse rows whose IDs aren't whole numbers from 1 to ``last``, once each."""
    if (
        type(rows) is not list
        or type(last) is not int
        or not 1 <= last <= LAST_ID_LIMIT
    ):
        invalid()
    seen = set()
    for row in rows:
        number = row.get("id") if type(row) is dict else None
        if type(number) is not int or not 1 <= number <= last or number in seen:
            invalid()
        seen.add(number)


def validate(values):
    """Refuse a campaign whose ``family_questions`` isn't the one stored form.

    Each question's page is one that every Family has. That a Closing page has words
    of its own too is for ``content_schema.validate_content_records``.
    """
    value = values[KEY]
    if type(value) is not dict or set(value) != KEYS:
        invalid()
    _ids(value["questions"], value["last_id"])
    if len(value["questions"]) > LIMIT:
        invalid()
    shown = shown_slots(values)
    for question in value["questions"]:
        kind = question.get("kind")
        if type(kind) is not str or kind not in {TICK, CHOICE, TEXT}:
            invalid()
        if set(question) != QUESTION_KEYS | (CHOOSE_KEYS if kind == CHOICE else set()):
            invalid()
        if type(question["page"]) is not str or question["page"] not in shown:
            invalid()
        plain_words(question["words"], WORDS_LIMIT)
        # The only way on from a mandatory box would be to tick it.
        if type(question["mandatory"]) is not bool or (
            kind == TICK and question["mandatory"]
        ):
            invalid()
        if kind == CHOICE:
            _choices(question["choices"], question["last_choice_id"])


def _choices(choices, last):
    """Refuse a question's choices that aren't two to ten, each with its words."""
    _ids(choices, last)
    if not FEWEST_CHOICES <= len(choices) <= MOST_CHOICES:
        invalid()
    for choice in choices:
        if set(choice) != CHOICE_KEYS:
            invalid()
        plain_words(choice["words"], CHOICE_LIMIT)


def _kept(before, before_last, after, after_last):
    """Whether no ID of ``after`` was given before to an item that has gone."""
    old = {row["id"] for row in before}
    return after_last >= before_last and all(
        row["id"] in old or row["id"] > before_last for row in after
    )


def keeps_ids(before, after):
    """Whether a change from ``before`` to ``after`` gives no ID a second time.

    Both are valid values, or None for none. A question keeps its kind too: an answer
    is read by it, so another kind is another question.
    """
    before, after = before or _NONE, after or _NONE
    old = {row["id"]: row for row in before["questions"]}
    return _kept(
        before["questions"], before["last_id"], after["questions"], after["last_id"]
    ) and all(
        row["kind"] == old[row["id"]]["kind"]
        and (
            row["kind"] != CHOICE
            or _kept(
                old[row["id"]]["choices"],
                old[row["id"]]["last_choice_id"],
                row["choices"],
                row["last_choice_id"],
            )
        )
        for row in after["questions"]
        if row["id"] in old
    )
