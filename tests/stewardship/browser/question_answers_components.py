"""Answers to your questions (#1063), served with its production template.

The page is rendered through the view's own reading of the answers at its real address,
with every question; with one question and one answer chosen; sorted by Family Z to A;
before the last Families submitted; with more rows than one PDF holds;
in Testing mode, with nothing that matches, before any Family submitted, for a campaign
without questions, and its two refusals.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.reports import questions as report
from parishkit.stewardship.reports.questions import SORTING, AnswersQuery
from parishkit.stewardship.web.tables import paginate

from ..family_pages_cases import choice, tick, written

PATH = reverse("admin:question_answers")
BUS = PATH + "?question=2&answer=2-4"
# The page before the last four Families submitted, one with a removed choice.
EARLIER = "/question-answers-earlier"
TOO_LONG = "/question-answers-too-long"
TESTING = "/question-answers-testing"
NO_MATCH = "/question-answers-no-match"
NOBODY = "/question-answers-nobody"
NOT_ASKED = "/question-answers-not-asked"
SUBMITTED = datetime(2054, 10, 20, 15, 30, tzinfo=UTC)
QUESTIONS = [
    choice(
        2,
        words="How does your household usually come to Mass?",
        last_choice_id=4,
        choices=[
            {"id": 1, "words": "By car"},
            {"id": 4, "words": "By bus"},
            {"id": 2, "words": "On foot"},
        ],
    ),
    tick(1, words="We would like a visit from the parish this winter."),
    written(
        3,
        words="Is there something we could do so that everyone in your household feels "
        "at home at Sunday Mass and at the gathering afterwards?",
    ),
]
NAMES = [
    "Abbott, Ruth",
    "Baker, Tom and Ana",
    "Castillo, Marisol",
    "Dunn, Peter and Claire",
    "Ellis, Grace",
    "Fontaine, Luc and Marie",
    "Garza, Elena",
    None,
    "Hughes, Owen and Beth",
    "Ito, Naomi",
]
TEXTS = [
    "More seats near the ramp would help my mother.",
    None,
    "Coffee after the 9 a.m. Mass, please.\nWe can bring the cups.",
    None,
    None,
    "Please keep the side door open until the last hymn ends: with a stroller, the "
    "front steps are hard, and we don't like to disturb the others.",
    None,
    None,
    "Larger print in the bulletin.",
    None,
]


def families():
    """Ten Families' answers: by car 4, by bus 3, on foot 1, a choice since removed 1
    and none 1; three ticks and four texts. One Family is no longer in ParishSoft."""
    found = []
    ways = [1, 4, 1, 2, None, 4, 1, 3, 4, 1]
    for index, (name, way, text) in enumerate(zip(NAMES, ways, TEXTS, strict=True)):
        answers = {"2": way, "1": index % 4 == 1 or None, "3": text}
        found.append(
            {
                "family_duid": 1040 + 7 * index,
                "family_name": name,
                "submitted_at": SUBMITTED + timedelta(hours=5 * index),
                "answers": {key: value for key, value in answers.items() if value},
            }
        )
    return found


def components(context, admin):
    """Each state of the page, and its refusals."""

    def page(paging, *, questions=QUESTIONS, rows=None, query=None, testing=False):
        """Render the page with ``paging``'s table choices and ``query``."""
        rows = report.answer_rows(questions, families()) if rows is None else rows
        query = (query or AnswersQuery()).fitted(questions)
        table = paginate(
            [row for row in rows if report.shown_by(row, query)],
            paging,
            carry=list(query.form_values().items()),
            sorting=SORTING,
        )
        for row in table.rows:
            # As link_families does: a Family's name opens its Timeline.
            row["family_id"] = row["family_name"] and UUID(int=row["family_duid"])
        return table, (
            "text/html",
            render_to_string(
                "stewardship/question-answers.html",
                context
                | report.page_context(questions, rows, query)
                | {"admin_chrome": admin, "table": table, "testing": testing},
            ),
        )

    first, served = page({})
    _, reversed_ = page({"sort": "-family"})
    return {
        PATH: served,
        f"{PATH}?{first.heading_query('family')}": reversed_,
        BUS: page({}, query=AnswersQuery("2", "2-4"))[1],
        EARLIER: page({}, rows=report.answer_rows(QUESTIONS, families()[:6]))[1],
        TOO_LONG: page({}, rows=report.answer_rows(QUESTIONS, families() * 17))[1],
        TESTING: page({}, testing=True)[1],
        NO_MATCH: page(
            {},
            questions=[QUESTIONS[1]],
            rows=report.answer_rows([QUESTIONS[1]], [families()[0]]),
            query=AnswersQuery("1", "1-given"),
        )[1],
        NOBODY: page({}, rows=[])[1],
        NOT_ASKED: page({}, questions=[], rows=[])[1],
    } | {
        # The view renders its refusal with its status alone, so the base draws it bare.
        f"/question-answers-error-{status}": (
            "text/html",
            render_to_string(
                "stewardship/question-answers-error.html", context | {"status": status}
            ),
        )
        for status in (400, 503)
    }
