"""The parish's own questions on Pages and emails (#1063).

Request-free: ``question_list`` builds what the Family form tab draws under its pages,
``posted_questions`` reads what it posts, and ``question_changes`` says a change in
words. ``campaigns.family_questions`` holds the rule and the stored value;
``page_order_views`` saves the questions with the order and the boxes, in one change.

What the tab posts. ``question`` names every row in the order shown, by its number: a
saved question's ID, and a higher one for a new row, which gets its real ID here.
``question_drop`` names the deleted ones. The fields of question 3 are ``q3-words``,
``q3-page``, ``q3-mandatory`` and, for a new one, ``q3-kind``. Of a Choose one,
``q3-choice`` and ``q3-drop`` are the same two lists for its choices, and ``q3-c2`` the
words of choice 2. So a saved row that a request leaves out is a refusal, never a
deletion, and a new row in which nothing was typed is passed over.
"""

import re
from dataclasses import dataclass, field

from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.stewardship.campaigns.family_pages import (
    QUESTIONS,
    holds_attend,
    questions,
    title_seen,
)
from parishkit.stewardship.campaigns.family_questions import (
    CHOICE,
    CHOICE_LIMIT,
    FEWEST_CHOICES,
    LIMIT,
    MOST_CHOICES,
    TEXT,
    TICK,
    WORDS_LIMIT,
)
from parishkit.stewardship.web.refusals import UserFacingError, UserFacingStale

from .page_boxes import HELD, HELD_LOCKED, page_names

KINDS = {
    CHOICE: _("Choose one"),
    TICK: _("Tick box"),
    TEXT: _("Short answer"),
}
# What a person choosing a kind needs to know of each.
KIND_NOTES = {
    CHOICE: _("Two to ten choices, such as Yes and No."),
    TICK: _(
        "An unticked box can't tell No from “didn't answer”. If you need to know, use "
        "Choose one with Yes and No."
    ),
    TEXT: _("The Family writes up to 500 characters."),
}
# From this many on, the list says what each question costs.
MANY = 5
# The most rows one request may name: ten questions, and new ones added and deleted.
MOST_ROWS = 40
LOCKED = _("These questions can't change once the campaign is scheduled or live.")
INCOMPLETE = _("The list of questions isn't complete.")
RELOAD = _("Nothing was changed. Reload the page and try again.")
NO_WORDS = _("Type the question.")
NO_CHOICE = _("Type the choice, or delete it.")
FEW_CHOICES = _("Type at least two choices.")
MANY_CHOICES = _("Type at most ten choices.")
SAME_CHOICE = _("Two choices have the same words.")
PLAIN = _("Use plain words: a placeholder doesn't work here.")
_NUMBER = re.compile(r"[1-9][0-9]{0,5}")


@dataclass
class ChoiceRow:
    """One choice of a question: its number, its words and its state on the page."""

    key: int
    words: str = ""
    saved: bool = False
    dropped: bool = False
    shown: bool = True
    wrong: bool = False


@dataclass
class QuestionRow:
    """One question as the tab draws or posts it; ``errors`` by "words" or "choices"."""

    key: int
    kind: str = CHOICE
    words: str = ""
    page: str = "welcome"
    mandatory: bool = False
    choices: list = field(default_factory=list)
    saved: bool = False
    dropped: bool = False
    errors: dict = field(default_factory=dict)

    @property
    def kind_name(self):
        """Its kind in words."""
        return KINDS[self.kind]

    @property
    def shown_choices(self):
        """The words of its choices."""
        return [choice.words for choice in self.choices if choice.words]

    @property
    def is_full(self):
        """Whether it shows as many choices as there can be."""
        return sum(choice.shown for choice in self.choices) >= MOST_CHOICES

    @property
    def empty(self):
        """Whether nothing was typed or chosen in it."""
        return (self.kind, self.page, self.mandatory) == (
            CHOICE,
            "welcome",
            False,
        ) and (not self.words and not self.shown_choices)


class QuestionsRefused(Exception):
    """Questions with something to correct: ``rows`` say what, each at its place."""

    def __init__(self, rows):
        """Keep the rows, which the answer draws."""
        super().__init__("The questions are refused.")
        self.rows = rows


def _drawn(question):
    """A saved question as a row, with room for as many choices as there can be, and
    always for the fewest: all the saved ones may be deleted."""
    choices = [
        ChoiceRow(choice["id"], choice["words"], saved=True)
        for choice in question.get("choices", ())
    ]
    if question["kind"] == CHOICE:
        choices += _blank_choices(
            question["last_choice_id"] + 1,
            max(MOST_CHOICES - len(choices), FEWEST_CHOICES),
        )
    return QuestionRow(
        question["id"],
        question["kind"],
        question["words"],
        question["page"],
        question["mandatory"],
        choices,
        saved=True,
    )


def _blank_choices(first, count, shown=0):
    """Rows for new choices, of which the first ``shown`` show."""
    return [ChoiceRow(first + number, shown=number < shown) for number in range(count)]


def question_list(values, slots, names, *, locked, rows=None):
    """What the tab draws of the questions.

    ``slots`` are the pages that a question can be on (``page_boxes.attend_pages``: the
    same as for "cannot attend Mass") and ``names`` the pages' names. ``rows`` are the
    posted ones of a refused Save, else the saved ones are drawn. ``spare`` is an empty
    row, hidden: Add a question shows it, or a copy, and ``pk-admin`` fills it in.
    """
    named = page_names(names)
    drawn = rows or [_drawn(question) for question in questions(values)]
    last = max(
        [(values.get(QUESTIONS) or {"last_id": 0})["last_id"], *(r.key for r in drawn)]
    )
    spare = QuestionRow(
        last + 1, choices=_blank_choices(1, MOST_CHOICES, FEWEST_CHOICES)
    )
    count = len(drawn)
    return {
        "locked": locked,
        "rows": [(row, named.get(row.page)) for row in drawn],
        "spare": spare,
        "pages": [{"slot": slot, "name": named[slot]} for slot in slots],
        "kinds": [(kind, name, KIND_NOTES[kind]) for kind, name in KINDS.items()],
        "count": count,
        "limit": LIMIT,
        "many": MANY,
        "fewest": FEWEST_CHOICES,
        "most": MOST_CHOICES,
        "is_many": count >= MANY,
        "is_full": count >= LIMIT,
        "places": range(1, count + 1),
        "words_limit": WORDS_LIMIT,
        "choice_limit": CHOICE_LIMIT,
    }


def cost(count):
    """What so many questions cost, said from the fifth on."""
    return _(
        "You have %(count)s questions; %(limit)s is the most. Each one makes the form "
        "longer for every Family. Ask only what the parish will use."
    ) % {"count": count, "limit": LIMIT}


def held(values, page, *, locked):
    """Why the page with this text can't be deleted: the form parts it holds, or None.

    A question, or "cannot attend Mass" while that box is on.
    """
    reasons = []
    if holds_attend(values, page):
        reasons.append(HELD_LOCKED if locked else HELD)
    asked = [one["words"] for one in questions(values) if one["page"] == page]
    if asked and locked:
        reasons.append(
            _(
                "This page holds a question of your own, and those can't change once "
                "the campaign is scheduled or live. So it can't be deleted. You can "
                "still move it and edit its text."
            )
        )
    elif asked:
        reasons.append(
            ngettext(
                "Your question “%(words)s” is on this page. To delete the page, first "
                "move the question to another page, or delete it, under Your own "
                "questions, and save.",
                "%(count)s of your questions are on this page. To delete the page, "
                "first move them to another page, or delete them, under Your own "
                "questions, and save.",
                len(asked),
            )
            % {"words": asked[0], "count": len(asked)}
        )
    return " ".join(map(str, reasons)) or None


# --------------------------------------------------------------- what was posted


def _numbers(posted, name):
    """The row numbers that a list field names."""
    return [int(each) for each in posted.getlist(name) if _NUMBER.fullmatch(each)]


def question_fields(posted):
    """The names of the questions' fields in a request, and those that may repeat."""
    many, once = {"question", "question_drop"}, set()
    for key in _numbers(posted, "question")[:MOST_ROWS]:
        start = f"q{key}-"
        many |= {f"{start}choice", f"{start}drop"}
        once |= {start + name for name in ("words", "page", "kind", "mandatory")}
        once |= {
            f"{start}c{number}"
            for number in _numbers(posted, f"{start}choice")[
                : MOST_CHOICES + FEWEST_CHOICES
            ]
        }
    return many | once, many


def _incomplete():
    """The refusal of a request whose rows aren't those the page drew."""
    return UserFacingError(INCOMPLETE, fix=RELOAD)


def _keys(posted, name, saved, last):
    """The rows a list field names: every ``saved`` one, once, and new ones above
    ``last``, the highest number ever given."""
    keys = _numbers(posted, name)
    if (
        len(keys) != len(posted.getlist(name))
        or len(set(keys)) != len(keys)
        or set(saved) - set(keys)
        or any(key <= last and key not in saved for key in keys)
    ):
        raise _incomplete()
    return keys


def _typed(posted, name):
    """A field's words on one line, without the space round them."""
    return " ".join(posted.get(name, "").split())


def _posted_choices(posted, start, question):
    """The choices of one posted Choose one."""
    saved = {choice["id"] for choice in question.get("choices", ())}
    keys = _keys(posted, f"{start}choice", saved, question.get("last_choice_id", 0))
    dropped = set(_numbers(posted, f"{start}drop"))
    return [
        ChoiceRow(key, _typed(posted, f"{start}c{key}"), key in saved, key in dropped)
        for key in keys
    ]


def _posted_rows(posted, values):
    """Every row that the page posted, in its order, but the new ones left empty."""
    saved = {question["id"]: question for question in questions(values)}
    last = (values.get(QUESTIONS) or {"last_id": 0})["last_id"]
    dropped = set(_numbers(posted, "question_drop"))
    rows = []
    for key in _keys(posted, "question", saved, last):
        start, question = f"q{key}-", saved.get(key, {})
        if key in dropped:
            if question:
                rows.append(_drawn(question))
                rows[-1].dropped = True
            continue
        kind = question.get("kind") or posted.get(f"{start}kind")
        if kind not in KINDS:
            # A new row that was deleted again posts nothing of its own.
            if any(name.startswith(start) for name in posted):
                raise _incomplete()
            continue
        row = QuestionRow(
            key,
            kind,
            _typed(posted, f"{start}words"),
            posted.get(f"{start}page", ""),
            kind != TICK and f"{start}mandatory" in posted,
            _posted_choices(posted, start, question) if kind == CHOICE else [],
            saved=bool(question),
        )
        if row.saved or not row.empty:
            rows.append(row)
    return rows


def _refusal(words, limit, empty):
    """What is wrong with typed words, or None (``family_pages.plain_words``)."""
    if not title_seen(words):
        return empty
    if len(words) > limit:
        return _("Use at most %(limit)s characters.") % {"limit": limit}
    if any(c in "{}" or ord(c) < 32 or 127 <= ord(c) < 160 for c in words):
        return PLAIN
    return None


def _check_choices(row):
    """Mark the choices to correct, and say the first reason."""
    kept = [c for c in row.choices if not c.dropped and (c.saved or c.words)]
    seen, reasons = {}, []
    for choice in kept:
        if reason := _refusal(choice.words, CHOICE_LIMIT, NO_CHOICE):
            choice.wrong = True
            reasons.append(reason)
            continue
        same = seen.setdefault(choice.words.casefold(), choice)
        if same is not choice:
            same.wrong = choice.wrong = True
            reasons.append(SAME_CHOICE)
    if not reasons and len(kept) < FEWEST_CHOICES:
        blank = [c for c in row.choices if not c.dropped and c not in kept]
        for choice in (blank or row.choices)[: FEWEST_CHOICES - len(kept)]:
            choice.wrong = True
        reasons.append(FEW_CHOICES)
    if not reasons and len(kept) > MOST_CHOICES:
        for choice in kept[MOST_CHOICES:]:
            choice.wrong = True
        reasons.append(MANY_CHOICES)
    if reasons:
        row.errors["choices"] = reasons[0]


def posted_questions(posted, values, slots, *, locked):
    """The new ``family_questions`` value, or None, from the tab's fields.

    A request without these fields changes none. Words that can't be used raise
    ``QuestionsRefused``, with every row that needs a correction marked. New questions
    and choices get the next IDs here, so a request can't give one a second time.
    """
    before = values.get(QUESTIONS)
    if not any(re.match(r"question|q[0-9]", name) for name in posted):
        return before
    if locked:
        raise UserFacingStale(
            LOCKED, fix=_("Nothing was changed. Reload the page."), reason="stale_page"
        )
    rows = _posted_rows(posted, values)
    kept = [row for row in rows if not row.dropped]
    if len(kept) > LIMIT:
        raise UserFacingError(
            _("There can be %(limit)s questions at most.") % {"limit": LIMIT},
            fix=_("Nothing was changed. Delete one first."),
        )
    for row in kept:
        if row.page not in slots:
            raise UserFacingError(
                _("A question can't be on that page."),
                fix=_(
                    "Nothing was changed. Choose a page that is in every Family's form."
                ),
            )
        if reason := _refusal(row.words, WORDS_LIMIT, NO_WORDS):
            row.errors["words"] = reason
        if row.kind == CHOICE:
            _check_choices(row)
    if any(row.errors for row in kept):
        raise QuestionsRefused(rows)
    if before is None and not kept:
        return None
    last = (before or {"last_id": 0})["last_id"]
    old, stored = {one["id"]: one for one in questions(values)}, []
    for row in kept:
        if not row.saved:
            last += 1
        stored.append(_stored(row, row.key if row.saved else last, old.get(row.key)))
    return {"last_id": last, "questions": stored}


def _stored(row, identifier, before):
    """One checked row as it is stored. ``before`` is the saved question, or None."""
    question = {
        "id": identifier,
        "page": row.page,
        "kind": row.kind,
        "words": row.words,
        "mandatory": row.mandatory,
    }
    if row.kind != CHOICE:
        return question
    last, choices = (before or {"last_choice_id": 0})["last_choice_id"], []
    for choice in row.choices:
        if choice.dropped or not choice.words:
            continue
        if not choice.saved:
            last += 1
        number = choice.key if choice.saved else last
        choices.append({"id": number, "words": choice.words})
    return question | {"last_choice_id": last, "choices": choices}


def refused_summary(rows):
    """The errors of refused rows for an error summary, each with its field."""
    errors = []
    for number, row in enumerate((row for row in rows if not row.dropped), start=1):
        for name, message in row.errors.items():
            target = f"q{row.key}-words"
            if name == "choices":
                wrong = next(choice.key for choice in row.choices if choice.wrong)
                target = f"q{row.key}-c{wrong}"
            said = _("Question %(number)s: %(message)s")
            errors.append(
                {
                    "field_id": target,
                    "message": said % {"number": number, "message": message},
                }
            )
    return errors


# --------------------------------------------------------------- the review


def _choice_changes(old, new):
    """What changed in the choices of one question, in sentences."""
    before = {choice["id"]: choice["words"] for choice in old["choices"]}
    after = {choice["id"]: choice["words"] for choice in new["choices"]}
    named = {"question": new["words"]}
    lines = [
        _("“%(question)s” has a new choice: “%(choice)s”.")
        % (named | {"choice": words})
        for number, words in after.items()
        if number not in before
    ]
    lines += [
        _(
            "In “%(question)s”, the choice “%(old)s” now reads “%(new)s”. An answer "
            "given in Testing now shows the new words."
        )
        % (named | {"old": before[number], "new": words})
        for number, words in after.items()
        if before.get(number, words) != words
    ]
    lines += [
        _(
            "“%(question)s” loses the choice “%(choice)s”. If a Family chose it in "
            "Testing, that counts as no answer."
        )
        % (named | {"choice": words})
        for number, words in before.items()
        if number not in after
    ]
    if [n for n in before if n in after] != [n for n in after if n in before]:
        lines.append(_("The choices of “%(question)s” are in a new order.") % named)
    return lines


def _row_changes(old, new, named, left):
    """What changed in one question that stays, in sentences."""
    words, lines = {"question": new["words"]}, []
    if old["words"] != new["words"]:
        lines.append(
            _(
                "“%(old)s” now reads “%(question)s”. An answer given in Testing now "
                "shows the new words."
            )
            % (words | {"old": old["words"]})
        )
    if old["page"] != new["page"]:
        pages = words | {"old": named.get(old["page"]), "new": named.get(new["page"])}
        lines.append(
            _(
                "“%(question)s” goes from “%(old)s” to “%(new)s”, where it stands at "
                "the end of the page."
            )
            % pages
        )
        if f"question_{new['id']}" in left:
            lines.append(
                _(
                    "It is also taken out of the text of “%(old)s”. The words there "
                    "stay: if they mention the question, edit them after you save."
                )
                % pages
            )
    if old["mandatory"] != new["mandatory"]:
        lines.append(
            (
                _(
                    "“%(question)s” is mandatory: a Family can't go on without an "
                    "answer, nor can Staff who fill in the form for it."
                )
                if new["mandatory"]
                else _("“%(question)s” is optional.")
            )
            % words
        )
    if new["kind"] == CHOICE:
        lines += _choice_changes(old, new)
    return lines


def question_changes(before, after, names, *, left=frozenset()):
    """A change of the questions for its review.

    ``lines`` are the changes in sentences and ``samples`` the new and changed
    questions as a Family reads them; ``warnings`` say what the parish may not want.
    ``before`` and ``after`` are the campaign's values, and ``left`` the names of the
    form parts that go out of a page's text.
    """
    named = page_names(names)
    old = {question["id"]: question for question in questions(before)}
    now = list(questions(after))
    kept = [question["id"] for question in now if question["id"] in old]
    added = [question for question in now if question["id"] not in old]
    gone = [question for key, question in old.items() if key not in kept]
    lines, samples = [], []
    for question in now:
        if question["id"] not in old:
            lines.append(
                _("New on “%(page)s”: “%(question)s”.")
                % {"page": named.get(question["page"]), "question": question["words"]}
            )
        elif question != old[question["id"]]:
            lines += _row_changes(old[question["id"]], question, named, left)
        else:
            continue
        samples.append(question)
    for question in gone:
        lines.append(
            _(
                "“%(question)s” is deleted. If a Family answered it in Testing, that "
                "answer no longer shows."
            )
            % {"question": question["words"]}
        )
        if f"question_{question['id']}" in left:
            lines.append(
                _(
                    "It is also taken out of the text of “%(page)s”. The words there "
                    "stay: if they mention the question, edit them after you save."
                )
                % {"page": named.get(question["page"])}
            )
    if kept != [key for key in old if key in kept]:
        lines.append(_("The questions are in a new order."))
    if added:
        lines.append(
            _(
                "A new question stands at the end of its page. To place it within the "
                "text, edit that page's text after you save, and choose Form part."
            )
        )
    if bool(old) != bool(now):
        lines.append(
            _(
                "The site's public Privacy policy now says that the parish asks "
                "questions of its own."
            )
            if now
            else _(
                "The site's public Privacy policy no longer says that the parish asks "
                "questions of its own."
            )
        )
    return {
        "lines": lines,
        "samples": samples,
        "warnings": _warnings(now, added),
    }


def _warnings(now, added):
    """Questions with the same words, and what many of them cost."""
    seen, twice = set(), {}
    for question in now:
        key = question["words"].casefold()
        if key in seen:
            twice.setdefault(key, question["words"])
        seen.add(key)
    warnings = [
        _(
            "Two questions have the same words: “%(question)s”. You couldn't tell "
            "their answers apart."
        )
        % {"question": words}
        for words in twice.values()
    ]
    if added and len(now) >= MANY:
        warnings.append(cost(len(now)))
    return warnings
