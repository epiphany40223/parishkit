"""Answers to your questions: what Families answered to the parish's own questions.

The parish may ask up to ten questions of its own on the Family form (#1063,
``campaigns/family_questions.py``). This report has one row for each Family that
submitted and each question, with the answer in the Family's latest response among
the answers that count now (``response_dashboard.counted_now``). It is a list to
read, with downloads: nobody reviews or handles an answer here.

An answer is a person's own words and may be private, and so may a question. Neither
is ever in a log, a notice, an audit entry or an address: the filters name a question
and a choice by ID.

Words for what isn't an answer: a tick box that isn't ticked is "Not ticked", since it
can't tell No from no answer; any other question without one is "No answer"; and a
choice that the parish has removed since, which only a Testing answer can hold, is
"A choice since removed" and counts as no answer.

Everything is read in Python by the web login, in one statement for all Families.
"""

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass

from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from parishkit.stewardship.campaigns.family_pages import questions as asked_by
from parishkit.stewardship.campaigns.family_questions import CHOICE, TICK
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.source.snapshot_names import name_rows
from parishkit.stewardship.source.source_status import NOT_IN_PARISHSOFT
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.exports import csv_cell
from parishkit.stewardship.web.tables import Sorting, fold, name_order

from . import testing_files

# What a row's answer is, beside a choice's own ID.
GIVEN, NONE, REMOVED = "given", "none", "removed"
TICKED, NOT_TICKED = _("Ticked"), _("Not ticked")
NO_ANSWER, REMOVED_CHOICE = _("No answer"), _("A choice since removed")
WITH_ANSWER, WITHOUT_ANSWER = _("With an answer"), _("Without an answer")
EVERY_QUESTION, EVERY_ANSWER = _("Every question"), _("Every answer")
# The page's columns, in its order, and every file's.
HEADINGS = ("Family", "Family DUID", "Question", "Answer", "Submitted")
# Submitted is wide enough for its time to stay on one line.
PDF_WEIGHTS = (11, 6, 15, 15, 11)
TITLE = "Answers to your questions"
PRIVACY = "Sensitive parish report. Share only with authorized recipients."
# The most rows one PDF holds. It is drawn on request inside the read guard's 60
# seconds, and drawing can't be stopped. With ten answers of 200 characters a Family,
# 500 rows took 15 s, and with every answer the longest allowed (500 characters) 25 s
# (December 26, 2026, on a developer's computer), so a server half as fast still has
# time. CSV and XLSX have no limit: 10,000 rows take about a second.
PDF_ROW_LIMIT = 500
# A menu's choice is one line; the table shows a question whole.
MENU_WORDS = 80
_QUESTION = re.compile(r"[1-9][0-9]{0,8}")
_ANSWER = re.compile(
    r"given|none|[1-9][0-9]{0,8}-(?:given|none|removed|[1-9][0-9]{0,8})"
)


class PdfTooLong(ValueError):
    """A PDF was asked for more rows than one holds (``PDF_ROW_LIMIT``)."""


class QuestionsChanged(Exception):
    """A download's question or choice went while its page was open."""


def refuse_long_pdf(fmt, count):
    """Raise ``PdfTooLong``, before anything is drawn, for a PDF above the limit."""
    if fmt == "pdf" and count > PDF_ROW_LIMIT:
        raise PdfTooLong("Too many rows for one PDF.")


def default_order(row):
    """By Family, then the questions in the parish's order."""
    return name_order(
        row["family_name"], row["family_duid"], row["place"], row["question"]
    )


# Submitted starts newest first. A Family without a name, and a question without an
# answer, sort last.
SORTING = Sorting.by_column(
    {
        "family": lambda row: fold(row["family_name"]) if row["family_name"] else None,
        "duid": lambda row: row["family_duid"],
        "question": lambda row: row["place"],
        "answer": lambda row: None if row["blank"] else fold(row["answer_words"]),
        "submitted": lambda row: row["submitted_at"],
    },
    default="family",
    descending_first=("submitted",),
    then=default_order,
)


@dataclass(frozen=True)
class AnswersQuery:
    """The page's filters: a question's ID, and one kind of answer, or "" for every.

    ``answer`` is ``given`` or ``none`` for every question alike, or, for the question
    chosen, that question's ID and what was answered: ``3-given``, ``3-none``,
    ``3-removed`` or a choice's ID, as in ``3-2``. So a choice never passes to another
    question that has a choice of the same ID.
    """

    question: str = ""
    answer: str = ""

    @classmethod
    def parse(cls, values):
        """Read ``values`` (single strings); anything else is a ValueError."""
        query = cls(values.get("question", ""), values.get("answer", ""))
        if query.question and not _QUESTION.fullmatch(query.question):
            raise ValueError("Unknown question filter.")
        if query.answer and not _ANSWER.fullmatch(query.answer):
            raise ValueError("Unknown answer filter.")
        return query

    def fitted(self, questions):
        """These filters without what the campaign's ``questions`` don't have.

        A question or a choice may go while a page is open, and another question may
        be chosen while the answer still names the earlier one: then every question,
        or every answer, is meant.
        """
        chosen = question_of(questions, self.question)
        if self.question and chosen is None:
            return AnswersQuery()
        offered = {value for value, _label in answer_menu(chosen)}
        return self if self.answer in offered else AnswersQuery(self.question)

    def form_values(self):
        """The filters as the page's forms carry them."""
        return {"question": self.question, "answer": self.answer}


def question_of(questions, number):
    """The question with the ID ``number`` (text), or None."""
    return next((one for one in questions if str(one["id"]) == number), None)


def answer_menu(question):
    """The Answer menu's ``(value, label)`` choices for ``question``, or for all."""
    every = ("", EVERY_ANSWER)
    if question is None:
        return [every, (GIVEN, WITH_ANSWER), (NONE, WITHOUT_ANSWER)]
    if question["kind"] == TICK:
        found = [(GIVEN, TICKED), (NONE, NOT_TICKED)]
    elif question["kind"] == CHOICE:
        found = [(str(one["id"]), one["words"]) for one in question["choices"]]
        found += [(REMOVED, REMOVED_CHOICE), (NONE, NO_ANSWER)]
    else:
        found = [(GIVEN, WITH_ANSWER), (NONE, NO_ANSWER)]
    return [every, *((f"{question['id']}-{key}", label) for key, label in found)]


def answer_to(question, answers):
    """``(key, words, blank)`` of one stored section's answer to ``question``.

    ``answers`` is a response's ``questions`` section, or None: a response from before
    the parish asked has none. ``key`` is what the Answer filter picks by, and
    ``blank`` says that the words are the system's, not an answer.
    """
    value = (answers or {}).get(str(question["id"]))
    if question["kind"] == TICK:
        return (GIVEN, str(TICKED), False) if value else (NONE, str(NOT_TICKED), True)
    if value is None:
        return NONE, str(NO_ANSWER), True
    if question["kind"] == CHOICE:
        for choice in question["choices"]:
            if choice["id"] == value:
                return str(value), choice["words"], False
        return REMOVED, str(REMOVED_CHOICE), True
    return GIVEN, value, False


def answer_rows(questions, families):
    """One row for each of ``families`` and each question.

    A Family is a dict of its ``family_duid``, ``family_name``, ``submitted_at`` and
    ``answers``, its response's section.
    """
    rows = []
    for family in families:
        shared = {
            key: family[key] for key in ("family_duid", "family_name", "submitted_at")
        }
        for place, question in enumerate(questions):
            key, words, blank = answer_to(question, family["answers"])
            rows.append(
                shared
                | {
                    "question": question["id"],
                    "question_words": question["words"],
                    "place": place,
                    "answer": key,
                    "answer_words": words,
                    "blank": blank,
                }
            )
    return rows


def read_answers(campaign_id, scope, snapshot):
    """``(questions, rows)`` of the campaign for the answers in ``scope``, unsorted.

    Runs inside the caller's campaign read guard. The questions are the campaign's
    present ones, in its order; ``snapshot`` is the ParishSoft data that names the
    Families. A Family that the data no longer has keeps no name. A campaign without
    questions reads no response.
    """
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    questions = asked_by(campaign.active_configuration.values)
    if not questions:
        return questions, []
    # Each Family's latest response, by the order the form counts them.
    found = (
        Submission.objects.filter(campaign_id=campaign_id, **scope.answers)
        .order_by("family_id", "-family_version")
        .distinct("family_id")
        .values_list("family__family_duid", "submitted_at", "answers__questions")
    )
    families = [
        {
            "family_duid": duid,
            "family_name": None,
            "submitted_at": submitted,
            "answers": answers,
        }
        for duid, submitted, answers in found
    ]
    if snapshot is not None:
        name_rows(snapshot, families)
    return questions, answer_rows(questions, families)


def shown_by(row, query):
    """Whether ``query``, already ``fitted``, lists ``row``."""
    if query.question and row["question"] != int(query.question):
        return False
    if not query.answer:
        return True
    if not query.question:
        return row["blank"] == (query.answer == NONE)
    return row["answer"] == query.answer.partition("-")[2]


def _menu(question, counts, chosen):
    """``question``'s Answer menu with how many rows each choice lists.

    "A choice since removed" is there only while a row has one, or it is ``chosen``.
    """
    found = []
    for value, label in answer_menu(question):
        if not value:
            count = None
        elif question is None:
            count = sum(
                number
                for (_id, _key, blank), number in counts.items()
                if blank == (value == NONE)
            )
        else:
            key = value.partition("-")[2]
            count = sum(counts[question["id"], key, blank] for blank in (False, True))
            if key == REMOVED and not count and value != chosen:
                continue
        found.append((value, label, count))
    return found


def page_context(questions, rows, query):
    """What the page's filters and its empty table say, beside the rows listed.

    ``rows`` are all of them, before any filter, and ``query`` is ``fitted``.
    ``answer_menus`` holds the Answer menu of every question by its ID, so the page
    can offer the right one as soon as a question is chosen; ``answers`` is the one
    of the question chosen now.
    """
    counts = Counter((row["question"], row["answer"], row["blank"]) for row in rows)
    answered = Counter(row["question"] for row in rows if not row["blank"])
    menus = [("", _menu(None, counts, query.answer))] + [
        (str(one["id"]), _menu(one, counts, query.answer)) for one in questions
    ]
    chosen = question_of(questions, query.question)
    answers = dict(menus)[query.question]
    return {
        "asked": bool(questions),
        "query": query,
        "questions": [
            (str(one["id"]), _menu_words(one, answered[one["id"]])) for one in questions
        ],
        "answer_menus": menus,
        "answers": answers,
        "total": len(rows),
        "pdf_limit": PDF_ROW_LIMIT,
        "question_name": chosen["words"] if chosen else str(EVERY_QUESTION),
        "answer_name": next(
            str(label) for value, label, _count in answers if value == query.answer
        ),
    }


def _menu_words(question, answered):
    """A question in the Question menu: cut to one line, with how many answered."""
    words = Truncator(question["words"]).chars(MENU_WORDS)
    if question["kind"] == TICK:
        return _("%(question)s (%(count)s ticked)") % {
            "question": words,
            "count": f"{answered:,}",
        }
    return _("%(question)s (%(count)s answered)") % {
        "question": words,
        "count": f"{answered:,}",
    }


def filter_words(questions, query):
    """The applied filters in words, for a file's report details."""
    chosen = question_of(questions, query.question)
    answer = next(
        label for value, label in answer_menu(chosen) if value == query.answer
    )
    question = f"“{chosen['words']}”" if chosen else EVERY_QUESTION
    return f"Question: {question}. Answer: {answer}."


def file_rows(rows, zone, *, time_text=None):
    """Each row's cells in ``HEADINGS`` order, its Submitted time in ``zone``.

    ``time_text`` writes the time as text (the PDF); otherwise it stays a time.
    """
    cells = []
    for row in rows:
        submitted = row["submitted_at"].astimezone(zone)
        cells.append(
            (
                row["family_name"] or NOT_IN_PARISHSOFT,
                row["family_duid"],
                row["question_words"],
                row["answer_words"],
                time_text(submitted) if time_text else submitted,
            )
        )
    return cells


def answers_csv(rows, zone, *, testing=False):
    """The rows as CSV: one header row, then the table."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(HEADINGS)
    writer.writerows(
        [csv_cell(value) for value in line] for line in file_rows(rows, zone)
    )
    return testing_files.marked_csv(buffer.getvalue().encode("utf-8"), testing)


def answers_xlsx(rows, zone, *, parish, campaign, as_of, filters, testing=False):
    """The rows as one styled sheet, then the "Report information" sheet."""
    from .xlsx_design import table_workbook

    return table_workbook(
        HEADINGS,
        file_rows(rows, zone),
        sheet_title=TITLE,
        freeze_first_column=True,
        information=(
            ("Report", TITLE),
            ("Parish", parish),
            ("Campaign", campaign),
            ("Downloaded at", as_of.astimezone(zone)),
            ("Display time zone", zone.key),
            ("Filters", filters),
            ("Rows in this file", f"{len(rows):,}"),
            ("Privacy", PRIVACY),
            *testing_files.details(testing),
        ),
        created=as_of,
        wrap_lines=True,
    )


def answers_pdf(rows, zone, *, parish, campaign, as_of, filters, testing=False):
    """The rows as the shared framed table (``pdf_design``).

    The same cells as the CSV and the XLSX, the times in the parish's compact
    format; the caller lends that format (``dates.using``).
    """
    from .pdf_design import PdfFrame, Table, draw_table, table_pages

    count = ngettext(
        "%(count)s row in this file.", "%(count)s rows in this file.", len(rows)
    ) % {"count": f"{len(rows):,}"}
    frame = PdfFrame(
        title=TITLE,
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(count, filters),
        notice=PRIVACY,
        note=testing_files.note(testing),
    )
    table = Table.weighted(HEADINGS, PDF_WEIGHTS)
    cells = [
        tuple(str(cell) for cell in line)
        for line in file_rows(
            rows,
            zone,
            time_text=lambda moment: dates.display_text(moment, compact=True),
        )
    ]
    pages = list(table_pages(table, cells, frame))
    output = io.BytesIO()
    frame.write(output, pages, len(pages), draw_table(table, frame), requested_at=as_of)
    return output.getvalue()
