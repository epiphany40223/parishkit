"""A spreadsheet shows every value whole, or says that it doesn't (#4340).

Staff type from these sheets and their printouts, so the end of an email or
name must never hide behind the next cell. The values themselves stay.
"""

import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.accounts import ministry_leader_exports
from parishkit.stewardship.audit import log_reads
from parishkit.stewardship.reports import census_changes, pledge_review_views
from parishkit.stewardship.reports.directory_rendering import render_directory
from parishkit.stewardship.reports.xlsx_design import (
    CELL_CHARACTERS,
    LONG_TEXT,
    LONG_WIDTH,
    MAX_LINES,
    MAX_WIDTH,
    table_workbook,
)

from .census_factory import row, shape
from .pledge_samples import item, pledge_row, review
from .test_directory_rendering import document as directory
from .test_directory_rendering import item as family

ZONE = ZoneInfo("America/Chicago")
NOW = datetime(2054, 10, 7, 3, 30, tzinfo=UTC)
CONTEXT = {"parish": "Example Parish", "campaign": "Stewardship", "as_of": NOW}
NOTE = LONG_TEXT.format("PDF or the CSV") + "\n"


def opened(body):
    """The first sheet of a workbook's bytes."""
    return load_workbook(io.BytesIO(body)).worksheets[0]


def column(sheet, heading):
    """The cells below ``heading``, and the column's width."""
    head = next(cell for cell in sheet[1] if cell.value == heading)
    cells = [line[head.column - 1] for line in sheet.iter_rows(min_row=2)]
    return cells, sheet.column_dimensions[head.column_letter].width


def pixels(width):
    """The room for text in a column of ``width`` (Excel's own rule)."""
    return width * 7 - 5


def emails(*values):
    """Census changes' workbook with one changed email for each value."""
    rows = [
        shape(row(id=str(number), field="email", submitted_value=value))
        for number, value in enumerate(values)
    ]
    return opened(census_changes.census_xlsx({"rows": rows}, ZONE, **CONTEXT))


@pytest.mark.parametrize(
    ("value", "needs"),
    [
        # What Arial at 10 points needs, in pixels, measured with the font.
        ("MMCDONALD.WOMMACK@GMAIL.COM", 254),
        ("maria.guadalupe.hernandez-castillo@example.org", 296),
    ],
)
def test_a_long_value_is_whole_wherever_it_stands(value, needs):
    """In capitals, and below the rows that once were the only ones measured."""
    cells, width = column(emails(*["a@example.org"] * 600, value), "Family's answer")
    assert cells[-1].value == value
    assert needs <= pixels(width) and width < MAX_WIDTH
    assert all(cell.alignment.wrap_text for cell in cells)


def test_every_text_wraps_in_a_row_without_a_height_of_its_own():
    """Excel fits such a row, also after a sort: a height would stay behind and
    cut the text that moves there. Numbers and dates don't wrap: their column is
    as wide as they are."""
    long = "Two words " * 20
    body = table_workbook(
        ("Text", "Number", "Time"),
        [
            ("short", 7, NOW.replace(tzinfo=None)),
            (long, 8, None),
            ("One\nTwo", 9, None),
            ("word " * 1000, 10, None),
        ],
        sheet_title="T",
    )
    sheet = opened(body)
    assert [cell.alignment.wrap_text for cell in sheet[2]] == [True, None, None]
    assert sheet["A3"].value == long
    assert [sheet.row_dimensions[n].height for n in range(2, 6)] == [None] * 4


def test_a_familys_own_lines_stay_lines_in_pledges():
    """ "100 shares" and "25 in June" once read as "100 shares25 in June"."""
    share = {
        "id": "22222222-2222-4222-8222-222222222222",
        "label": "Other",
        "short": "Other",
        "text": "100 shares\n25 in June",
    }
    rows = [pledge_row(item("to_enter_by_hand", review("accepted")), shares=[share])]
    sheet = opened(pledge_review_views.pledges_xlsx(rows, ZONE, **CONTEXT))
    for heading in ("Share methods", "Share methods to enter"):
        (cell,), _ = column(sheet, heading)
        assert "100 shares\n25 in June" in cell.value
        assert cell.alignment.wrap_text


def test_a_long_text_gets_a_wider_column_before_anything_else():
    """As wide as it needs; the text stays as it was."""
    text = "word " * 500
    cells, width = column(
        opened(table_workbook(("Note",), [(text,), ("b",)], sheet_title="T")), "Note"
    )
    assert cells[0].value == text
    assert MAX_WIDTH < width < LONG_WIDTH


@pytest.mark.parametrize(
    "text",
    [
        "word " * 1000,
        "One line\n" * (MAX_LINES + 1),
        # Wider letters than Latin ones: 32 lines or more in Arial.
        "широкие слова " * 260,
    ],
)
def test_a_text_no_row_can_show_says_so_first(text):
    """Then all of it follows; a column that wouldn't help stays narrow."""
    sheet = opened(table_workbook(("Note",), [(text,), ("b",)], sheet_title="T"))
    cells, width = column(sheet, "Note")
    assert cells[0].value == NOTE + text and cells[0].data_type == "s"
    assert cells[1].value == "b"
    assert width < MAX_WIDTH if "\n" in text else width == LONG_WIDTH


def test_an_early_break_in_a_long_word_is_counted():
    """Excel breaks a word wider than its column after a hyphen, so 31 lines of
    letters may take 32: the line then stands there once too often."""
    word = "x" * int((LONG_WIDTH - 1) * MAX_LINES / 1.1)
    sheet = opened(table_workbook(("Note",), [(word,)], sheet_title="T"))
    assert sheet["A2"].value == NOTE + word


def test_the_line_never_costs_a_cell_its_end():
    """Excel holds 32,767 characters: a cell that full keeps its own text."""
    text = "x" * (CELL_CHARACTERS - 3) + "END"
    sheet = opened(table_workbook(("Note",), [(text,)], sheet_title="T"))
    assert sheet["A2"].value == text


def test_a_list_without_a_pdf_names_its_csv():
    """System logs and Ministry leaders have no PDF to send the reader to."""
    log = {
        "created_at": NOW,
        "source": "worker",
        "level": "error",
        "event": "sample",
        "actor": None,
        "actor_words": "",
        "actor_id": None,
        "correlation_id": None,
        "campaign_id": None,
        "subject_id": None,
        "details": {"text": "word " * 1000},
    }
    leader = {
        "name": "Choir",
        "leaders": [{"name": f"Leader {n}", "status": "Invited"} for n in range(40)],
        "note": "",
    }
    for body in (
        log_reads.export_body([log], "xlsx", ZONE, as_of=NOW),
        ministry_leader_exports.export_body(
            "by-ministry", [leader], "xlsx", ZONE, **CONTEXT
        ),
    ):
        texts = [str(cell.value) for cell in opened(body)[2]]
        assert any(text.startswith(LONG_TEXT.format("CSV")) for text in texts)


@pytest.mark.parametrize("postal", [False, True])
def test_a_family_code_is_whole_and_the_file_names_its_time_zone(postal):
    """The code on one line in both files; and the zone of their times."""
    output = io.BytesIO()
    report = directory([family()], postal=postal)
    render_directory(report, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    (code,), width = column(book.worksheets[0], "Family code")
    # Arial at 10 points needs 75 pixels for it.
    assert code.value == "ABCDEFGH" and pixels(width) >= 75
    details = dict(book["Report information"].iter_rows(values_only=True))
    assert details["Display time zone"] == "America/Detroit"
