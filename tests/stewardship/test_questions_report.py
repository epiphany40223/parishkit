"""Answers to your questions (#1063): its rows, filters, files, page and menu entry."""

import csv
import io
import re
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string
from django.test import RequestFactory
from openpyxl import load_workbook

from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Capability, Principal, allows
from parishkit.stewardship.reports import pdf_design, question_views
from parishkit.stewardship.reports import questions as report
from parishkit.stewardship.reports.information_rendering import FORMAT_NOTE
from parishkit.stewardship.reports.questions import SORTING, AnswersQuery
from parishkit.stewardship.web.tables import paginate

from .family_pages_cases import choice, tick, written

ZONE = ZoneInfo("America/Chicago")
SUBMITTED = datetime(2026, 11, 3, 18, 30, tzinfo=UTC)
WAYS, VISIT, WISH = choice(2, 1, 4, last=4), tick(1), written(3, words="A wish?")
ASKED = [WAYS, VISIT, WISH]


def family(duid=7, name="Smith, Ann", answers=None, submitted=SUBMITTED):
    """One Family's latest response, as ``read_answers`` gathers it."""
    return {
        "family_duid": duid,
        "family_name": name,
        "submitted_at": submitted,
        "answers": answers,
    }


FAMILIES = [
    family(answers={"2": 4, "1": True, "3": "Tea"}),
    family(8, "Jones, Bo", {"2": 3}),
    family(9, None, None),
]


def listed(query, questions=ASKED, families=FAMILIES):
    """``(Family DUID, question, answer)`` of each row ``query`` lists."""
    fitted = query.fitted(questions)
    return [
        (row["family_duid"], row["question"], row["answer_words"])
        for row in report.answer_rows(questions, families)
        if report.shown_by(row, fitted)
    ]


@pytest.mark.parametrize(
    ("question", "answers", "expected"),
    [
        (VISIT, {"1": True}, ("given", "Ticked", False)),
        (VISIT, {}, ("none", "Not ticked", True)),
        (VISIT, None, ("none", "Not ticked", True)),
        (WAYS, {"2": 4}, ("4", "Way 4", False)),
        (WAYS, {"2": 3}, ("removed", "A choice since removed", True)),
        (WAYS, {"1": True}, ("none", "No answer", True)),
        (WISH, {"3": "Tea\nor coffee"}, ("given", "Tea\nor coffee", False)),
        (WISH, {}, ("none", "No answer", True)),
        (WISH, None, ("none", "No answer", True)),
    ],
)
def test_what_an_answer_reads(question, answers, expected):
    """A missing key is no answer, also in a response from before the question."""
    assert report.answer_to(question, answers) == expected


def test_one_row_for_each_family_and_question():
    """In the parish's order; an answer to a question that went is in no row."""
    assert listed(AnswersQuery()) == [
        (7, 2, "Way 4"),
        (7, 1, "Ticked"),
        (7, 3, "Tea"),
        (8, 2, "A choice since removed"),
        (8, 1, "Not ticked"),
        (8, 3, "No answer"),
        (9, 2, "No answer"),
        (9, 1, "Not ticked"),
        (9, 3, "No answer"),
    ]
    assert listed(AnswersQuery(), [VISIT]) == [
        (7, 1, "Ticked"),
        (8, 1, "Not ticked"),
        (9, 1, "Not ticked"),
    ]


@pytest.mark.parametrize(
    ("question", "answer", "expected"),
    [
        ("", "given", [(7, 2), (7, 1), (7, 3)]),
        ("", "none", [(8, 2), (8, 1), (8, 3), (9, 2), (9, 1), (9, 3)]),
        ("2", "", [(7, 2), (8, 2), (9, 2)]),
        ("2", "2-4", [(7, 2)]),
        ("2", "2-1", []),
        ("2", "2-removed", [(8, 2)]),
        ("2", "2-none", [(9, 2)]),
        ("1", "1-given", [(7, 1)]),
        ("1", "1-none", [(8, 1), (9, 1)]),
        ("3", "3-given", [(7, 3)]),
        # What the campaign, or the question chosen, doesn't have: everything.
        ("2", "2-3", [(7, 2), (8, 2), (9, 2)]),
        ("2", "1-given", [(7, 2), (8, 2), (9, 2)]),
        ("2", "given", [(7, 2), (8, 2), (9, 2)]),
        ("1", "1-removed", [(7, 1), (8, 1), (9, 1)]),
    ],
)
def test_the_filters(question, answer, expected):
    """By a question's ID and by what was answered to it."""
    found = [row[:2] for row in listed(AnswersQuery(question, answer))]
    assert found == expected
    assert len(listed(AnswersQuery("9", "9-given"))) == 9


@pytest.mark.parametrize(
    "values",
    [
        {"question": "x"},
        {"question": "0"},
        {"question": "2\n"},
        {"question": "-1"},
        {"answer": "x"},
        {"answer": "2-"},
        {"answer": "2-x"},
        {"answer": "How do you come to Mass?"},
        {"question": "1" * 10},
    ],
)
def test_a_filter_is_an_id_or_refused(values):
    """No words pass as a filter."""
    with pytest.raises(ValueError):
        AnswersQuery.parse(values)


def order(sort):
    """The rows' ``(Family DUID, question)`` in ``sort``."""
    table = paginate(
        report.answer_rows(ASKED, FAMILIES),
        {"sort": sort} if sort else {},
        sorting=SORTING,
    )
    return [(row["family_duid"], row["question"]) for row in table.rows]


def test_the_sorts():
    """By Family, then in the parish's order. No name and no answer sort last."""
    assert order("") == [(d, q) for d in (8, 7, 9) for q in (2, 1, 3)]
    assert order("-family") == [(d, q) for d in (7, 8, 9) for q in (2, 1, 3)]
    assert order("question")[:4] == [(8, 2), (7, 2), (9, 2), (8, 1)]
    assert order("answer")[:3] == [(7, 3), (7, 1), (7, 2)]
    assert order("-answer")[:3] == [(7, 2), (7, 1), (7, 3)]
    assert order("duid")[:3] == [(7, 2), (7, 1), (7, 3)]


CONTEXT = dict(parish="P", campaign="C", as_of=SUBMITTED)


def test_the_csv_neutralises_and_keeps_an_answer():
    """An answer that a spreadsheet would run is text; its lines stay."""
    rows = report.answer_rows([WISH], [family(answers={"3": "=1+1\nTea, please"})])
    [head, line] = csv.reader(
        io.StringIO(report.answers_csv(rows, ZONE).decode("utf-8-sig"))
    )
    assert head == list(report.HEADINGS)
    assert line[:5] == ["Smith, Ann", "", "7", "A wish?", "'=1+1\nTea, please"]
    assert line[5].startswith("2026-11-03")


def test_every_file_says_which_families_have_left(monkeypatch):
    """ParishSoft status, right after the name, holds the page's badge (#4315):
    for a Family that left the campaign, and for one that ParishSoft no longer
    has, whose name is blank. One read marks all the rows."""
    families = [family(), family(8, "Jones, Bo"), family(9, None)]
    rows = report.answer_rows([VISIT], families)
    read = []

    def left(campaign_id, rows):
        """A ``link_families`` stand-in: Family 8 has left the campaign."""
        read.append((campaign_id, len(rows)))
        for each in rows:
            each["family_active"] = each["family_duid"] != 8

    monkeypatch.setattr(question_views, "link_families", left)
    body = question_views.export_body(5, rows, "F", "csv", ZONE)
    lines = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert read == [(5, 3)]
    assert lines[0][:3] == ["Family", "ParishSoft status", "Family DUID"]
    expected = [
        ["Smith, Ann", "", "7"],
        ["Jones, Bo", "No longer in this campaign", "8"],
        ["", "Not in ParishSoft", "9"],
    ]
    assert [line[:3] for line in lines[1:]] == expected
    body = report.answers_xlsx(rows, ZONE, filters="F", **CONTEXT)
    sheet = load_workbook(io.BytesIO(body)).worksheets[0]
    found = [[str(cell or "") for cell in line[:3]] for line in sheet.values]
    assert found[1:] == expected


def pdf_details(monkeypatch, answer):
    """The lines under the PDF's title, for one Family's ``answer``."""
    frames = []
    make = pdf_design.PdfFrame

    def keep(**values):
        """Keep the frame's lines, then make it."""
        frames.append(values["details"])
        return make(**values)

    with monkeypatch.context() as patch:
        patch.setattr(pdf_design, "PdfFrame", keep)
        rows = report.answer_rows([WISH], [family(answers={"3": answer})])
        report.answers_pdf(rows, ZONE, filters="F", **CONTEXT)
    return frames[0]


def test_the_files_explain_the_codes_of_an_emoji(monkeypatch):
    """The PDF only where it prints one (#4315); the XLSX as other files do."""
    note = f"{pdf_design.FORMAT_LABEL}: {FORMAT_NOTE}"
    assert pdf_details(monkeypatch, "Thanks \U0001f64f")[2:] == (note,)
    assert pdf_details(monkeypatch, "Zoë: “thanks”\nBo")[2:] == ()
    rows = report.answer_rows([WISH], [family(answers={"3": "\U0001f64f"})])
    body = report.answers_xlsx(rows, ZONE, filters="F", **CONTEXT)
    table, information = load_workbook(io.BytesIO(body)).worksheets
    assert table["E2"].value == "\U0001f64f"
    values = dict(line[:2] for line in information.iter_rows(values_only=True))
    assert values[pdf_design.FORMAT_LABEL].startswith("Unsupported characters")


def test_the_xlsx_holds_text_and_names_the_filters():
    """No formula from an answer; the second sheet says which rows it holds."""
    rows = report.answer_rows([WISH], [family(answers={"3": "=1+1"})])
    body = report.answers_xlsx(
        rows, ZONE, filters=report.filter_words([WISH], AnswersQuery("3")), **CONTEXT
    )
    table, information = load_workbook(io.BytesIO(body)).worksheets
    assert table["E2"].value == "=1+1" and table["E2"].data_type == "s"
    values = dict(line[:2] for line in information.iter_rows(values_only=True))
    assert values["Filters"] == "Question: “A wish?”. Answer: Every answer."
    assert values["Rows in this file"] == "1"


def test_the_pdf_draws_the_longest_answer():
    """500 characters in many lines, and the longest question."""
    question = written(3, words="W" * 300)
    rows = report.answer_rows([question], [family(answers={"3": "a\n" * 250})])
    body = report.answers_pdf(
        rows, ZONE, filters=report.filter_words([question], AnswersQuery()), **CONTEXT
    )
    assert body.startswith(b"%PDF")


def page(query=None, *, questions=ASKED, families=FAMILIES, testing=False):
    """The page as the view draws it."""
    rows = report.answer_rows(questions, families)
    query = (query or AnswersQuery()).fitted(questions)
    table = paginate(
        [row for row in rows if report.shown_by(row, query)],
        {},
        carry=list(query.form_values().items()),
        sorting=SORTING,
    )
    return render_to_string(
        "stewardship/question-answers.html",
        report.page_context(questions, rows, query)
        | {"table": table, "testing": testing},
    )


def options(html, name):
    """The texts of the choices in the menu ``name``."""
    menu = re.search(rf'<select [^>]*name="{name}".*?</select>', html, re.S).group()
    return re.findall(r"<option [^>]*>(.*?)</option>", menu)


def test_the_page_lists_the_rows_with_their_counts():
    """The filters with their counts, the rows and the download."""
    html = page()
    assert "<h1>Answers to your questions</h1>" in html
    assert options(html, "question") == [
        "Every question",
        "How do you come to Mass? (1 answered)",
        "I want a visit (1 ticked)",
        "A wish? (1 answered)",
    ]
    assert options(html, "answer") == [
        "Every answer",
        "With an answer (3)",
        "Without an answer (6)",
    ]
    assert html.count('<span class="cell-blank">') == 6
    assert "Not in ParishSoft" in html
    assert 'action="/admin/reports/question-answers/exports/"' in html
    chosen = page(AnswersQuery("2", "2-4"))
    assert options(chosen, "answer") == [
        "Every answer",
        "Way 1 (0)",
        "Way 4 (1)",
        "A choice since removed (1)",
        "No answer (1)",
    ]
    assert '<option value="2-4" selected>Way 4 (1)</option>' in chosen
    assert '<input type="hidden" name="answer" value="2-4">' in chosen
    # One template of choices for each question, and one for every question.
    assert re.findall(r'data-when="(\d*)"', chosen) == ["", "2", "1", "3"]


def test_a_full_parish_is_listed_by_page_and_offers_every_file():
    """1,000 Families with ten questions: one page of rows, and no file has a limit
    of rows (a PDF that takes too long is refused while it is drawn)."""
    asked = [written(number) for number in range(1, 11)]
    given = {str(number): "Tea" for number in range(1, 11)}
    many = [family(number, f"Smith {number}", given) for number in range(1, 1001)]
    rows = report.answer_rows(asked, many)
    assert len(rows) == 10_000
    html = page(questions=asked, families=many)
    assert html.count('<th scope="row">') == 50
    button = re.search(r'<button[^>]*value="pdf"[^>]*>', html).group()
    assert " disabled" not in button
    assert report.answers_csv(rows, ZONE).count(b"\r\n") == 10_001


def test_a_removed_choice_is_offered_only_when_there_is_one():
    """Or while it is the choice applied, so that the menu can show it."""
    kept = [family(answers={"2": 4})]
    html = page(AnswersQuery("2"), families=kept)
    assert "A choice since removed" not in html
    html = page(AnswersQuery("2", "2-removed"), families=kept)
    assert "A choice since removed (0)" in options(html, "answer")


def test_a_long_question_is_cut_only_in_the_menu():
    """The table has it whole."""
    words = "word " * 59 + "end?"
    html = page(questions=[written(3, words=words)])
    assert f"<td>{words}</td>" in html
    [_every, shown] = options(html, "question")
    assert shown.endswith("… (1 answered)") and len(shown) < 100


def test_an_answer_is_escaped_and_keeps_its_lines():
    """A person's own words, never markup."""
    html = page(families=[family(answers={"3": "<b>Tea</b>\nplease"})])
    assert "&lt;b&gt;Tea&lt;/b&gt;<br>please" in html and "<b>Tea" not in html


def test_the_page_says_why_it_is_empty():
    """No question, no Family yet, or no match for the filters it names."""
    html = page(questions=[], families=[])
    assert "asks no questions of the parish's own" in html
    assert "table-filters" not in html and "table-export" not in html
    assert "No Family has submitted the form yet." in page(families=[])
    html = page(AnswersQuery("2", "2-1"))
    assert (
        "No answers match these filters: Question “How do you come to Mass?”, "
        "Answer “Way 1”."
    ) in html


def test_testing_shows_the_notice_in_the_table_region():
    """It redraws with the rows."""
    region = page(testing=True).split("data-table-region", 1)[1]
    assert "data-testing-answers" in region
    assert "data-testing-answers" not in page()


def test_only_administrators_and_staff_may_open_it():
    """The menu entry and the page check the same capability."""
    [entry] = [one for one in navigation.MENU if one.name == "question_answers"]
    assert entry.capability is Capability.CAMPAIGN_REPORT
    leader = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({4}))
    staff = Principal(uuid4(), frozenset({"staff"}), frozenset())
    assert not allows(leader, Capability.CAMPAIGN_REPORT)
    assert allows(staff, Capability.CAMPAIGN_REPORT)
    assert allows(staff, Capability.REPORT_EXPORT)


@pytest.mark.parametrize(
    "query",
    ["search=Tea", "question=x", "question=1&question=2", "answer=Tea", "sort=words"],
)
def test_an_unknown_choice_is_refused_whatever_else_is_there(query):
    """The page reads every parameter, so none is ignored without a word."""
    request = RequestFactory().get("/admin/reports/question-answers/?" + query)
    with pytest.raises(ValueError):
        question_views._choices(request, False)
    request = RequestFactory().post("/x")
    request.POST = QueryDict(query + "&browser_timezone=UTC")
    with pytest.raises(ValueError):
        question_views._choices(request, True)
