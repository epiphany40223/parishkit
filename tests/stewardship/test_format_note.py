"""The note on character codes spells them as the file prints them (#4319)."""

import io
from dataclasses import replace

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import pdf_design, questions
from parishkit.stewardship.reports.information_rendering import (
    FORMAT_NOTE,
    information_pdf,
    information_xlsx,
    visible_text,
)
from parishkit.stewardship.reports.timeline_pdf import timeline_pdf

from . import test_financial_documents as financial
from . import test_information_rendering as information
from . import test_ministry_followup_exports as ministry
from . import test_questions_report as answers
from . import test_timeline_pdf as timeline

# An emoji, and words that hold a backslash of their own.
TYPED = "Thanks \U0001f64f \\uABCD"
CODED = ("\\U0001f64f", "\\\\uABCD")


def with_typed(document, column=0):
    """``document`` with ``TYPED`` in one cell of its first row."""
    row = list(document.rows[0])
    row[column] = TYPED
    return replace(document, rows=(tuple(row), *document.rows[1:]))


def answers_pdf(output):
    """The PDF of Answers to your questions, with ``TYPED`` as an answer."""
    rows = questions.answer_rows([answers.WISH], [answers.family(answers={"3": TYPED})])
    output.write(
        questions.answers_pdf(rows, answers.ZONE, filters="F", **answers.CONTEXT)
    )


# Every way a PDF draws the note: a card's field, the timeline's own block and
# a line under the title.
PDFS = {
    "information": lambda out: information_pdf(with_typed(information.document()), out),
    "ministry": lambda out: information_pdf(with_typed(ministry.document()), out),
    "financial": lambda out: information_pdf(
        with_typed(financial.document([financial.row()])), out
    ),
    "timeline": lambda out: timeline_pdf(with_typed(timeline.document(), 2), out),
    "answers": answers_pdf,
}


@pytest.mark.parametrize("kind", PDFS)
def test_a_pdf_spells_the_note_and_the_codes_alike(monkeypatch, kind):
    """One backslash in both, while a typed backslash is still doubled."""
    drawn = []
    monkeypatch.setattr(
        pdf_design.Canvas,
        "text",
        lambda canvas, x, y, text, *args, **kwargs: drawn.append(text),
    )
    PDFS[kind](io.BytesIO())
    words = " ".join(drawn)
    assert "(\\uXXXX" in words and " \\UXXXXXXXX);" in words
    assert all(code in words for code in CODED)
    assert "\\\\U" not in words


def test_an_xlsx_spells_the_note_with_one_backslash():
    """The Report information sheet has the note exactly as written."""
    output = io.BytesIO()
    information_xlsx(with_typed(information.document()), output)
    table, details = load_workbook(io.BytesIO(output.getvalue())).worksheets
    assert table["A2"].value == "Thanks \U0001f64f \\\\uABCD"
    values = dict(details.iter_rows(values_only=True))
    assert values[pdf_design.FORMAT_LABEL] == FORMAT_NOTE


def test_only_the_product_s_own_note_is_exempt():
    """The same words from a person are escaped as any other value."""
    assert visible_text(FORMAT_NOTE) == FORMAT_NOTE
    for typed in (str(FORMAT_NOTE), f"{FORMAT_NOTE}", FORMAT_NOTE[:]):
        assert visible_text(typed) == FORMAT_NOTE.replace("\\", "\\\\")
