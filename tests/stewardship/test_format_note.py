"""The note on character codes spells them as the file prints them (#4319)."""

import io
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import (
    census_changes,
    comparison_documents,
    limitations,
    pdf_design,
    pledge_review_views,
    questions,
    renewals,
)
from parishkit.stewardship.reports.directory_rendering import render_directory
from parishkit.stewardship.reports.information_rendering import (
    FORMAT_NOTE,
    information_pdf,
    information_xlsx,
    visible_text,
)
from parishkit.stewardship.reports.timeline_pdf import timeline_pdf

from . import test_directory_rendering as directory
from . import test_financial_documents as financial
from . import test_information_rendering as information
from . import test_limitations_report as limits
from . import test_ministry_followup_exports as ministry
from . import test_questions_report as answers
from . import test_renewals as renewing
from . import test_timeline_pdf as timeline
from .census_factory import row, shape
from .pledge_samples import item, pledge_row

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


def pledges_pdf(name):
    """Pledges' PDF with one Family ``name``."""
    rows = [pledge_row(item(), family_name=name)]
    return pledge_review_views.pledges_pdf(rows, answers.ZONE, **answers.CONTEXT)


def census_pdf(name):
    """Census changes' PDF with ``name`` as the value to type."""
    rows = [shape(row(field="first_name", submitted_value=name))]
    return census_changes.census_pdf({"rows": rows}, answers.ZONE, **answers.CONTEXT)


def renewals_pdf(name):
    """Memberships to renew's PDF with one Member ``name``."""
    rows = [renewing.row(member_name=name)]
    return renewals.renewals_pdf(rows, answers.ZONE, filters="F", **answers.CONTEXT)


def limitations_pdf(name):
    """Limitations' PDF with one Member ``name``."""
    result = limits.result()
    result["members"][0]["member_name"] = name
    shaped = limitations.shape_result(result)
    return limitations.limitations_pdf(shaped, answers.ZONE, **answers.CONTEXT)


def directory_pdf(name, *, postal=False):
    """The Family directory's PDF, or its mail merge's, with one head ``name``."""
    head = {"name": name, "first": name, "last": "", "emails": []}
    report = directory.document([directory.item(heads=[head])], postal=postal)
    output = io.BytesIO()
    render_directory(report, output, format="pdf")
    return output.getvalue()


# The PDFs with the note under their title, each made with one name (#4340).
UNDER_TITLE = {
    "pledges": pledges_pdf,
    "census": census_pdf,
    "renewals": renewals_pdf,
    "limitations": limitations_pdf,
    "directory": directory_pdf,
    "postal": lambda name: directory_pdf(name, postal=True),
}
# Every way a PDF draws the note: a card's field, the timeline's own block and
# a line under the title.
PDFS = {kind: lambda out, make=make: make(TYPED) for kind, make in UNDER_TITLE.items()}
PDFS |= {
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


@pytest.mark.parametrize("kind", UNDER_TITLE)
def test_a_pdf_without_codes_has_no_note(monkeypatch, kind):
    """The line would only take room from the list."""
    drawn = []
    monkeypatch.setattr(
        pdf_design.Canvas,
        "text",
        lambda canvas, x, y, text, *args, **kwargs: drawn.append(text),
    )
    UNDER_TITLE[kind]("José")
    assert any("José" in text for text in drawn)
    assert not any(pdf_design.FORMAT_LABEL in text for text in drawn)


def test_a_tab_and_a_line_separator_are_layout_not_codes():
    """A list pasted from a spreadsheet keeps its numbers apart, and Unicode's own
    separators break the line (#4365). Beside a real code they are no codes."""
    pasted = "- milk\t2\u2028- eggs\t12\u2029Thanks"
    assert pdf_design.safe(pasted) == "- milk    2\n- eggs    12\nThanks"
    assert not pdf_design.needs_escape([pasted])
    assert pdf_design.needs_escape([pasted + "\u200b"])
    assert pdf_design.safe(FORMAT_NOTE) == FORMAT_NOTE


def test_a_pdf_draws_a_pasted_list_line_by_line(monkeypatch):
    """The whole way to the page, with no note; XLSX keeps the tab."""
    drawn = []
    monkeypatch.setattr(
        pdf_design.Canvas,
        "text",
        lambda canvas, x, y, text, *args, **kwargs: drawn.append(text),
    )
    report = information.document()
    values = list(report.rows[0])
    values[0] = "milk\t2\u2028eggs\t12"
    report = replace(report, rows=(tuple(values), *report.rows[1:]))
    information_pdf(report, io.BytesIO())
    for line in ("milk    2", "eggs    12"):
        assert any(text.startswith(line) for text in drawn)
    assert not any("\\u" in text for text in drawn)
    output = io.BytesIO()
    information_xlsx(report, output)
    table = load_workbook(io.BytesIO(output.getvalue())).worksheets[0]
    assert table["A2"].value == values[0]


def test_text_kept_on_one_line_takes_a_separator_as_a_space():
    """A chart's legend and a card's chip are measured whole, and a line break has
    no width (#4365)."""
    drawn = []
    canvas = SimpleNamespace(
        figure=SimpleNamespace(add_artist=lambda line: None, transFigure=None),
        color=lambda token: "black",
        text=lambda x, y, text, *args: drawn.append(text),
    )
    line = {"role": "current", "name": "Our\u2028Campaign", "points": [(1, 2), (2, 3)]}
    comparison_documents.draw_legend(canvas, [{"lines": [line]}], 100)
    assert drawn == ["Our Campaign"]
    record = pdf_design.Record(title="Card", fields=(), tag="To\u2028review")
    assert pdf_design._chip(record) == "To review"


def test_the_mail_merge_explains_only_codes_it_prints(monkeypatch):
    """Its cards leave the emails out, so a letter there needs no note."""
    drawn = []
    monkeypatch.setattr(
        pdf_design.Canvas,
        "text",
        lambda canvas, x, y, text, *args, **kwargs: drawn.append(text),
    )
    emails = [{"value": "\u6c11@example.org", "valid": True}]
    head = {"name": "Ann", "first": "Ann", "last": "", "emails": emails}
    for postal in (False, True):
        report = directory.document([directory.item(heads=[head])], postal=postal)
        drawn.clear()
        render_directory(report, io.BytesIO(), format="pdf")
        assert any(pdf_design.FORMAT_LABEL in text for text in drawn) is not postal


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
