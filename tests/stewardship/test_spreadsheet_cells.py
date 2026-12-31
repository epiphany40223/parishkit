"""The review lists' spreadsheets hold amounts and times as values (#4067).

Pledges, Limitations and Census changes: number cells staff can sum and date
cells they can sort, while the CSV and the PDF keep their text.
"""

import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles.numbers import BUILTIN_FORMATS
from openpyxl.utils import get_column_letter

from parishkit.stewardship.reports import (
    census_changes,
    limitations,
    pledge_review_views,
)
from parishkit.stewardship.reports.information_rendering import (
    MONEY_FORMAT,
    xlsx_cell,
)
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.xlsx_design import style_table

from .census_factory import SUBMITTED as CHANGED
from .census_factory import row, shape
from .pledge_samples import SUBMITTED, item, pledge_row, review

ZONE = ZoneInfo("America/Chicago")
CONTEXT = {"parish": "Example Parish", "campaign": "Stewardship", "as_of": SUBMITTED}
AMOUNTS = (
    "Annual pledge",
    "Reviewer's annual pledge",
    "Annual pledge to enter",
    "ParishSoft annual pledge",
)
CANNOT = "Cannot contribute"
NONE_COUNTED = "Nothing on the campaign's funds and dates"


def pledges():
    """An Edit, a pledge as given, one to review, a declined and an unknown one."""
    accepted = review("accepted", entered=True)
    return [
        pledge_row(
            item(
                "to_enter_by_hand",
                review(
                    "accepted_edited", amount=Decimal("1300.00"), frequency="monthly"
                ),
                observed="60.00",
            )
        ),
        pledge_row(
            item("entered_by_hand", accepted, observed="0.00"),
            annual=MoneyAmount(123456789012),
        ),
        pledge_row(item(), annual=MoneyAmount(6000)),
        pledge_row(
            item("to_enter_by_hand", review("accepted")),
            cannot_give=True,
            annual=MoneyAmount(None),
        ),
        pledge_row(item(), annual=MoneyAmount(None)),
    ]


def table(sheet):
    """A sheet's rows below its heading, as dicts of cells by heading."""
    headings, *rows = sheet.iter_rows()
    return [
        {head.value: cell for head, cell in zip(headings, line, strict=True)}
        for line in rows
    ]


def local(moment):
    """What a date cell holds for ``moment``: the zone's clock, no zone."""
    return moment.astimezone(ZONE).replace(tzinfo=None)


def assert_date(cell, moment):
    """A native date-time cell in Excel's own format, wide enough for it."""
    assert cell.is_date and cell.number_format == BUILTIN_FORMATS[22]
    assert cell.value == local(moment)
    width = cell.parent.column_dimensions[cell.column_letter].width
    assert width >= len("12/31/2026 11:59 PM")


def pledges_book():
    """The Pledges workbook of ``pledges()``, opened."""
    body = pledge_review_views.pledges_xlsx(pledges(), ZONE, **CONTEXT)
    return load_workbook(io.BytesIO(body))


def test_a_pledges_amounts_are_numbers_and_a_missing_one_is_blank():
    """Never a zero where there is no amount; words only where they say why."""
    rows = table(pledges_book()["Pledges"])
    assert [[line[name].value for name in AMOUNTS] for line in rows] == [
        [1200, 1300, 1300, 60],
        [1234567890.12, None, 1234567890.12, NONE_COUNTED],
        [60, None, None, None],
        [CANNOT, None, 0, None],
        ["Unavailable", None, None, None],
    ]
    for line in rows:
        for name in AMOUNTS:
            if isinstance(line[name].value, int | float):
                assert line[name].data_type == "n"
                assert line[name].number_format == MONEY_FORMAT


def test_a_pledges_amounts_add_up():
    """What Excel's SUM gives: the numbers of a column, text and blanks left out."""
    rows = table(pledges_book()["Pledges"])
    sums = {
        name: sum(
            Decimal(str(line[name].value))
            for line in rows
            if line[name].data_type == "n" and line[name].value is not None
        )
        for name in AMOUNTS
    }
    assert sums == {
        "Annual pledge": Decimal("1234569150.12"),
        "Reviewer's annual pledge": Decimal("1300"),
        "Annual pledge to enter": Decimal("1234569190.12"),
        "ParishSoft annual pledge": Decimal("60"),
    }


def test_a_pledges_times_are_dates_and_the_file_says_their_zone():
    """Submitted, Entered at and Last decision at; blank without one."""
    book = pledges_book()
    rows = table(book["Pledges"])
    assert_date(rows[0]["Submitted"], SUBMITTED)
    assert_date(rows[0]["Last decision at"], SUBMITTED)
    assert rows[0]["Entered at"].value is None
    assert_date(rows[1]["Entered at"], SUBMITTED)
    assert rows[2]["Last decision at"].value is None
    details = {
        label.value: value for label, value in book["Report information"].iter_rows()
    }
    assert details["Display time zone"].value == "America/Chicago"
    assert details["Pledges in this file"].value == "5"
    assert_date(details["Downloaded at"], SUBMITTED)


def test_a_decision_no_longer_in_force_leaves_empty_cells():
    """The Family changed its pledge since: no amount, no time, not even an
    empty text, which would count as a value in a column of dates."""
    edited = review("accepted_edited", amount=Decimal("1300"), frequency="monthly")
    rows = [pledge_row(item("to_review", edited, in_force=False))]
    body = pledge_review_views.pledges_xlsx(rows, ZONE, **CONTEXT)
    (line,) = table(load_workbook(io.BytesIO(body))["Pledges"])
    for name in (*AMOUNTS[1:], "Entered at", "Last decision at"):
        assert line[name].value is None and line[name].data_type == "n", name


def test_a_pledges_csv_keeps_its_text():
    """Amounts with their cents, times in ISO 8601 with the offset."""
    body = pledge_review_views.pledges_csv(pledges(), ZONE).decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(body)))
    assert [[line[name] for name in AMOUNTS] for line in rows] == [
        ["$1,200.00", "$1,300.00", "$1,300.00", "$60.00"],
        ["$1,234,567,890.12", "", "$1,234,567,890.12", NONE_COUNTED],
        ["$60.00", "", "", ""],
        [CANNOT, "", "$0.00", ""],
        ["Unavailable", "", "", ""],
    ]
    assert rows[0]["Submitted"] == "2054-10-06T10:30:00-05:00"
    assert rows[0]["Entered at"] == rows[2]["Last decision at"] == ""


def test_limitations_times_are_dates():
    """Both sheets; the CSV keeps ISO 8601 text."""
    shaped = {
        "members": [
            {
                "family_name": "Example",
                "family_duid": 10,
                "member_name": "Alex Example",
                "member_duid": 3,
                "proposed": False,
                "submitted_at": SUBMITTED,
                "placement": item_placement(),
                "in_force": False,
            }
        ],
        "families": [
            {
                "family_name": "Example",
                "family_duid": 10,
                "kind": "family",
                "submitted_at": SUBMITTED + timedelta(days=60),
                "placement": item_placement(),
                "in_force": False,
            }
        ],
    }
    body = limitations.limitations_xlsx(shaped, ZONE, **CONTEXT)
    book = load_workbook(io.BytesIO(body))
    assert_date(table(book["Members"])[0]["Submitted"], SUBMITTED)
    # After the clocks changed: the zone's own offset on that day.
    later = SUBMITTED + timedelta(days=60)
    assert_date(table(book["Families"])[0]["Submitted"], later)
    text = limitations.limitations_csv(shaped, ZONE).decode("utf-8-sig")
    assert ",2054-10-06T10:30:00-05:00," in text
    assert ",2054-12-05T09:30:00-06:00," in text


def item_placement():
    """Any stage: these rows only need one to word."""
    return pledge_row(item())["placement"]


def test_census_change_times_are_dates():
    """Submitted and Recorded at; a change nobody recorded has a blank cell."""
    decided = CHANGED + timedelta(days=1, minutes=7)
    result = {
        "rows": [
            shape(row()),
            shape(
                row(
                    id="2",
                    resolution_action="entered",
                    resolution_at=decided,
                    resolution_by="staff@example.org",
                    resolution_note="",
                )
            ),
        ]
    }
    body = census_changes.census_xlsx(result, ZONE, **CONTEXT)
    first, second = table(load_workbook(io.BytesIO(body))[census_changes.TITLE])
    submitted, recorded = (census_changes.HEADINGS[index] for index in (13, 15))
    assert_date(first[submitted], CHANGED)
    assert first[recorded].value is None
    assert_date(second[recorded], decided)
    text = census_changes.census_csv(result, ZONE).decode("utf-8-sig")
    lines = list(csv.DictReader(io.StringIO(text)))
    assert lines[0][submitted] == "2054-10-05T09:30:00-05:00"
    assert [line[recorded] for line in lines] == ["", "2054-10-06T09:37:00-05:00"]


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (MoneyAmount(-99999999999), "-$999,999,999.99"),
        (datetime(2054, 12, 31, 23, 59), "12/31/2054 11:59 PM"),
    ],
)
def test_a_column_fits_every_amount_and_time(value, shown):
    """Also one far down the list, or Excel would show ``####`` there."""
    sheet = Workbook().active
    sheet.append(["A", "B"])
    for number in range(2, 604):
        xlsx_cell(sheet, number, 1, None)
        sheet.cell(number, 2, "x")
    xlsx_cell(sheet, 603, 1, value)
    style_table(sheet)
    assert sheet.column_dimensions[get_column_letter(1)].width > len(shown)
