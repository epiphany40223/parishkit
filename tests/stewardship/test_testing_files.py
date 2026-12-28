"""A file of Testing answers says so in every format; a Production one is as
it was (#3151; reports spec, "Testing answers in an export")."""

import csv
import io
from codecs import BOM_UTF8
from dataclasses import replace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import pdf_design, pledge_review_views
from parishkit.stewardship.reports.census_changes import (
    HEADINGS,
    census_csv,
    census_pdf,
    census_xlsx,
)
from parishkit.stewardship.reports.charts import pdf_frame
from parishkit.stewardship.reports.information_rendering import (
    information_csv,
    information_xlsx,
)
from parishkit.stewardship.reports.participation import participation_csv
from parishkit.stewardship.reports.pdf_design import PdfFrame
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.spreadsheets import participation_xlsx
from parishkit.stewardship.reports.testing_files import (
    DETAIL,
    NOTE,
    audit_mode,
    details,
    download_name,
    marker,
    rehearsal_of,
)

from . import test_ministry_followup_exports as ministry_samples
from .census_factory import SUBMITTED, row, shape
from .digest_samples import document as dashboard
from .test_timeline_exports import PAYLOAD
from .test_timeline_exports import document as timeline

UTC = ZoneInfo("UTC")
PLACE = {"parish": "P", "campaign": "C", "as_of": SUBMITTED}


def cells(body):
    """Every cell of a workbook's bytes, by sheet name."""
    book = load_workbook(io.BytesIO(body))
    return {
        sheet.title: [[cell.value for cell in line] for line in sheet.iter_rows()]
        for sheet in book.worksheets
    }


def written(write, document):
    """What ``write(document, stream)`` writes."""
    stream = io.BytesIO()
    write(document, stream)
    return stream.getvalue()


def test_a_marked_csv_opens_with_the_note_then_the_table():
    """The note, a blank row, then the Production CSV byte for byte."""
    body = census_csv({"rows": [shape(row())]}, UTC)
    marked = census_csv({"rows": [shape(row())]}, UTC, testing=True)
    # Excel's mark (#4067) stays the file's first bytes, before the note.
    assert body.startswith(BOM_UTF8) and marked.startswith(BOM_UTF8 + b"Testing mode")
    assert marked.endswith(b"\r\n\r\n" + body.removeprefix(BOM_UTF8))
    lines = list(csv.reader(io.StringIO(marked.decode("utf-8-sig"))))
    assert lines[:3] == [[DETAIL, NOTE], [], list(HEADINGS)]


def test_a_census_file_says_testing_in_each_format(monkeypatch):
    """The XLSX's Report information and the PDF's footer on every page."""
    result = {"rows": [shape(row())]}
    plain = cells(census_xlsx(result, UTC, **PLACE))
    marked = cells(census_xlsx(result, UTC, **PLACE, testing=True))
    assert marked.pop("Report information") == [
        *plain.pop("Report information"),
        [DETAIL, NOTE],
    ]
    assert marked == plain
    frames, write = [], PdfFrame.write

    def keep(frame, *args, **values):
        """Keep the frame every page of the file is drawn in."""
        frames.append(frame)
        return write(frame, *args, **values)

    monkeypatch.setattr(pdf_design.PdfFrame, "write", keep)
    census_pdf(result, UTC, **PLACE)
    census_pdf(result, UTC, **PLACE, testing=True)
    assert [frame.note for frame in frames] == ["", NOTE]
    assert "Testing" in " ".join(text for _kind, text in frames[1].footer_lines)


def test_a_pledges_workbook_says_testing_in_its_report_information():
    """The Production workbook with one more detail."""
    plain = cells(pledge_review_views.pledges_xlsx([], UTC, **PLACE))
    marked = cells(pledge_review_views.pledges_xlsx([], UTC, **PLACE, testing=True))
    assert DETAIL not in {label for label, _value in plain["Report information"]}
    assert marked["Report information"].pop() == [DETAIL, NOTE]
    assert marked == plain


@pytest.mark.parametrize("lean", [False, True])
def test_a_ministry_file_says_testing_for_every_reader(lean):
    """A Ministry leader's lean file says it too, and Staff's says what a
    leader receives in Testing."""
    built = {}
    original = ministry_samples.queue_document

    def both(*args, **values):
        """Build the sample's document as a rehearsal's as well."""
        built["testing"] = original(*args, **values, testing=True)
        return original(*args, **values)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ministry_samples, "queue_document", both)
        plain = ministry_samples.document(lean=lean)
    marked = built["testing"]
    assert plain.header_rows == () and DETAIL not in dict(plain.metadata)
    assert marked.header_rows == ((DETAIL, NOTE),)
    assert dict(marked.metadata)[DETAIL] == NOTE and marked.rows == plain.rows
    assert PdfFrame.for_document(marked).note == NOTE
    if not lean:
        assert "only published values" in dict(marked.metadata)["Contacts"]
        assert "who asked to join" in dict(plain.metadata)["Contacts"]
    opening = written(information_csv, marked).decode("utf-8-sig").split("\r\n")[:2]
    assert opening == [f'{DETAIL},"{NOTE}"', ""]


def test_a_testing_timeline_says_so_in_each_format():
    """The CSV's first row, the XLSX's title rows and the PDF's footer."""
    plain = timeline()
    marked = timeline(payload=PAYLOAD | {"mode": "testing"})
    assert plain.header_rows == () and PdfFrame.for_document(plain).note == ""
    assert PdfFrame.for_document(marked).note == NOTE
    body = written(information_csv, marked)
    assert body.startswith(BOM_UTF8 + f'{DETAIL},"{NOTE}"\r\n\r\nWhen,'.encode())
    assert body.endswith(written(information_csv, plain).removeprefix(BOM_UTF8))
    sheet = cells(written(information_xlsx, marked))["Timeline"]
    assert ["Mode", "Testing rehearsal"] in [line[:2] for line in sheet]


def test_a_testing_dashboard_export_says_so_in_each_format():
    """Every table's header block, the report details and the PDF's footer."""
    plain = dashboard().participation
    marked = replace(plain, testing=True)
    assert marked.header_rows == (*plain.header_rows, (DETAIL, NOTE))
    assert [pdf_frame(value).note for value in (plain, marked)] == ["", NOTE]
    assert NOTE in written(participation_csv, marked).decode()
    assert NOTE not in written(participation_csv, plain).decode()
    sheets = cells(written(participation_xlsx, marked))
    assert [DETAIL, NOTE] in [line[:2] for line in sheets["Report information"]]


def test_the_marker_the_name_and_the_audit_are_a_rehearsals_only():
    """Live answers add nothing anywhere."""
    epoch = uuid4()
    scope, live = (
        ResponseScope(uuid4(), "testing", epoch),
        ResponseScope(uuid4()),
    )
    assert marker(scope) == {"mode": "testing", "epoch": str(epoch)}
    assert rehearsal_of(marker(scope)) == epoch
    assert audit_mode(scope) == {"report_mode": "testing"}
    for nothing in (live, None):
        assert marker(nothing) == audit_mode(nothing) == {}
    assert details(False) == ()
    assert download_name("a", "now", "csv", True) == "a-testing-now.csv"
    assert download_name("a", "now", "csv", False) == "a-now.csv"
