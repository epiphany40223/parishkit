"""Detached financial export documents render every format from one capture."""

import csv
import io
import re
from codecs import BOM_UTF8
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from parishkit.stewardship.reports.financial import FREQUENCY_LABELS, FinancialQuery
from parishkit.stewardship.reports.financial_documents import (
    HEADINGS,
    UNPROVEN,
    financial_document,
    headings,
)
from parishkit.stewardship.reports.information_rendering import (
    render_information,
    visible_text,
)
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.xlsx_design import LONG_TEXT
from parishkit.stewardship.source.snapshot_names import FAMILY_NAMES_FULL
from parishkit.stewardship.web.dates import Span, csv_text

MOMENT = datetime(2026, 9, 19, 15, 4, tzinfo=UTC)
# A capture keeps the filters as SQL read them (#2324: no scope).
PARAMETERS = {"filters": FinancialQuery().sql_filters(), "proof": None}

NEW_YORK = ZoneInfo("America/New_York")
# The header block above the CSV's and XLSX sheet's table (R59 on #2324):
# Report, Families counted and Source as of, then a blank row, so the
# table's heading row is row 5.
HEAD = 5


def csv_table(output):
    """The CSV's table (heading row first), after its header block."""
    records = list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))
    assert [row[0] for row in records[:3]] == [
        "Report",
        "Families counted",
        "Source as of",
    ]
    assert records[3] == []
    return records[HEAD - 1 :]


def shift(reference):
    """An XLSX cell reference written for a heading in row 1, under the block."""
    column, number = re.fullmatch(r"([A-Z]+)(\d+)", reference).groups()
    return f"{column}{int(number) + HEAD - 1}"


def row(**changes):
    """One shaped page row, as the read model hands it to the template."""
    return {
        "id": str(UUID(int=97)),
        "family_name": "Example <Family>",
        "family_duid": 1234567,
        "active": True,
        "submitted_at": MOMENT,
        "first_submitted_at": MOMENT.replace(day=1),
        "family_version": 2,
        "annual": MoneyAmount(123450),
        "installment": MoneyAmount(10288),
        "frequency": "monthly",
        "frequency_label": FREQUENCY_LABELS["monthly"],
        "shares": [
            {"label": "Online giving", "text": ""},
            {"label": "Another way", "text": "Stock gift"},
        ],
        "source_pledge": MoneyAmount(120000),
        "source_contributions": MoneyAmount(10000),
        "staff_entered": False,
        "edited": False,
    } | changes


def result(rows, *, proven=True):
    """A shaped complete projection with its whole-result summary."""
    return {
        "metadata": {
            "id": str(UUID(int=96)),
            "name": "Sample campaign",
            "timezone": "America/Chicago",
            "source_id": str(UUID(int=95)),
            "source_generation": 12,
            "source_as_of": MOMENT,
            "family_names": FAMILY_NAMES_FULL,
            "giving_observed_at": (
                MOMENT.replace(day=10).isoformat() if proven else None
            ),
            "observed_at": MOMENT.isoformat(),
            "comparison_start": "2025-07-01",
            "comparison_end": "2026-06-30",
            "giving_through": date(2026, 6, 30) if proven else None,
        },
        "summary": {
            "families": len(rows),
            "annual_total": MoneyAmount(sum(item["annual"].cents for item in rows)),
            "frequencies": [(label, 1) for label in FREQUENCY_LABELS.values()],
            "shares": [("Online giving", 1), ("Another way", 1)],
            "no_share": 0,
        },
        "total": len(rows),
        "rows": rows,
    }


def document(rows, *, proven=True, timezone="America/New_York"):
    """Build the document the worker renders, in the requester's timezone."""
    return financial_document(
        result(rows, proven=proven),
        PARAMETERS,
        parish_name="Sample Parish",
        requested_at=MOMENT,
        timezone=timezone,
    )


def test_rows_word_money_status_shares_and_local_instants():
    """Every cell says what the page's cell says, in the export timezone."""
    unproven = row(
        active=None,
        annual=MoneyAmount(0),
        installment=MoneyAmount(None),
        frequency="",
        frequency_label=FREQUENCY_LABELS["none"],
        shares=[],
        source_pledge=MoneyAmount(None),
        source_contributions=MoneyAmount(None),
    )
    built = document([row(), unproven, row(active=False)])
    assert built.item_count == 3 and len(built.headings) == len(HEADINGS)
    assert built.rows[0] == (
        "Example <Family>",
        # ParishSoft status (#1216): blank for a current Family.
        "",
        "1234567",
        MoneyAmount(123450),
        "Monthly",
        MoneyAmount(10288),
        "Online giving; Another way: Stock gift",
        MoneyAmount(120000),
        MoneyAmount(10000),
        datetime(2026, 9, 19, 11, 4, tzinfo=NEW_YORK),
        datetime(2026, 9, 1, 11, 4, tzinfo=NEW_YORK),
        # Entered by Staff (#794): the Family submitted it itself.
        "No",
        # Edited on Pledges (#2196): no reviewer's Edit is in force.
        "No",
    )
    # The page's columns in its order, without internal references
    # (decisions B1 and E1); ParishSoft status follows the name (#1216).
    assert HEADINGS[:3] == ("Family", "ParishSoft status", "Family DUID")
    assert built.rows[2][1] == "No longer in this campaign"
    assert "Family status" not in HEADINGS and "Family version" not in HEADINGS
    assert "Response reference" not in HEADINGS
    # A zero pledge has no frequency or installment; unproven money is typed
    # unavailable, which every renderer words, never a zero.
    assert built.rows[1][3:9] == (
        MoneyAmount(0),
        "No frequency",
        "",
        "None chosen",
        MoneyAmount(None),
        MoneyAmount(None),
    )
    metadata = dict(built.metadata)
    assert metadata["Report"] == "Financial stewardship detail"
    # Typed display-zone values; each renderer formats them (see #221).
    assert metadata["Source as of"] == datetime(2026, 9, 19, 11, 4, tzinfo=NEW_YORK)
    assert metadata["Family names"] == FAMILY_NAMES_FULL
    # The money's own read time is stated apart from the source promotion time.
    assert metadata["ParishSoft giving read as of"] == datetime(
        2026, 9, 10, 11, 4, tzinfo=NEW_YORK
    )
    assert metadata["Captured at"] == metadata["Source as of"]
    assert metadata["Requested at"] == metadata["Source as of"]
    assert metadata["Display time zone"] == "America/New_York"
    assert metadata["Campaign date-filter time zone"] == "America/Chicago"
    assert metadata["ParishSoft comparison period"] == Span(
        date(2025, 7, 1), date(2026, 6, 30)
    )
    assert csv_text(metadata["ParishSoft comparison period"]) == (
        "2025-07-01 through 2026-06-30"
    )
    assert metadata["ParishSoft giving data read through"] == date(2026, 6, 30)
    assert metadata["Matching Families"] == "3"
    # The population the figures count, in the page's words (#2324): the
    # default, today's campaign Families.
    assert metadata["Families counted"] == "In this campaign today"
    assert metadata["Total annual pledges"] == MoneyAmount(246900)
    # Counts are wrapped values, never keys, so a long label cannot break a PDF.
    assert "Monthly: 1" in metadata["Pledges by frequency"].split("\n")
    assert metadata["Pledges by share method"] == "Online giving: 1\nAnother way: 1"
    assert metadata["No share method chosen"] == "0"
    assert "Sort: name" in metadata["Filters and sort"]
    assert "{" not in metadata["Filters and sort"]


@pytest.mark.parametrize(
    ("active", "counted"),
    [
        ("any", "Including Families that left"),
        ("inactive", "Including Families that left"),
        ("unavailable", "Including Families that left"),
        ("active", "In this campaign today"),
    ],
)
def test_a_file_names_the_population_its_capture_counted(active, counted):
    """The capture keeps SQL's filters, whose ``active`` carries Families
    counted (#2324), so a file names its population from them, one
    captured before #2324 (In this campaign was ``active`` "active") too."""
    built = financial_document(
        result([row()]),
        PARAMETERS | {"filters": PARAMETERS["filters"] | {"active": active}},
        parish_name="Sample Parish",
        requested_at=MOMENT,
        timezone="America/New_York",
    )
    assert dict(built.metadata)["Families counted"] == counted


def drawn_pdf_text(render, monkeypatch):
    """Every text line ``render`` draws on its PDF pages, with the PDF's bytes.

    Spies on the shared page canvas, so the real renderer still writes the
    file; matplotlib's embedded fonts keep the text out of plain reach in
    the PDF's bytes.
    """
    from parishkit.stewardship.reports import pdf_design

    lines, draw = [], pdf_design.Canvas.text

    def spy(self, x, y, text, *args, **kwargs):
        """Record one drawn line, then draw it."""
        lines.append(text)
        return draw(self, x, y, text, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", spy)
    output = io.BytesIO()
    render(output)
    return lines, output.getvalue()


@pytest.mark.parametrize(
    ("active", "counted"),
    [("any", "Including Families that left"), ("active", "In this campaign today")],
)
def test_every_format_heads_its_file_with_the_captured_population(
    active, counted, monkeypatch
):
    """R59 on #2324: CSV, XLSX and PDF say "Families counted: …" in the
    header block under the title, beside Source as of, from the capture's
    own filters; the report information keeps its Families counted row."""
    from openpyxl import load_workbook

    built = financial_document(
        result([row()]),
        PARAMETERS | {"filters": PARAMETERS["filters"] | {"active": active}},
        parish_name="Sample Parish",
        requested_at=MOMENT,
        timezone="America/New_York",
    )
    source_as_of = dict(built.metadata)["Source as of"]
    output = io.BytesIO()
    render_information(built, output, format="csv")
    records = list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))
    assert records[:4] == [
        ["Report", "Financial stewardship detail"],
        ["Families counted", counted],
        ["Source as of", csv_text(source_as_of)],
        [],
    ]
    assert tuple(records[4]) == built.headings
    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    sheet = book["Financial stewardship detail"]
    assert [(sheet.cell(r, 1).value, sheet.cell(r, 2).value) for r in (1, 2)] == [
        ("Report", "Financial stewardship detail"),
        ("Families counted", counted),
    ]
    assert sheet["A3"].value == "Source as of"
    assert sheet["B3"].value == source_as_of.replace(tzinfo=None)
    assert sheet["A4"].value is None and sheet["A5"].value == "Family"
    # The heading row stays the frozen and printed one.
    assert sheet.freeze_panes == "B6" and sheet.print_title_rows == "$5:$5"
    information = dict(
        (cells[0].value, cells[1].value)
        for cells in book["Report information"].iter_rows()
    )
    assert information["Families counted"] == counted
    book.close()
    lines, body = drawn_pdf_text(
        lambda stream: render_information(built, stream, format="pdf"), monkeypatch
    )
    assert body.startswith(b"%PDF")
    title = lines.index("Financial stewardship detail")
    # The frame's capture line sits across from the title, then the
    # population is the first line under it.
    assert lines[title + 1].startswith("Captured September 19, 2026")
    assert lines[title + 2] == f"Families counted: {counted}"
    assert lines.count(f"Families counted: {counted}") == lines.count(
        "Financial stewardship detail"
    )


def test_a_family_no_longer_in_parishsoft_has_a_blank_name_and_its_status():
    """The page's badge is a column of its own in every format (#1216)."""
    built = document([row(family_name=None, active=None)])
    assert built.rows[0][:2] == ("", "Not in ParishSoft")


def test_an_unproven_capture_says_unavailable_never_zero():
    """Without a proven giving read the file explains, and no total reads as zero."""
    built = document([row(source_pledge=MoneyAmount(None))], proven=False)
    metadata = dict(built.metadata)
    assert metadata["ParishSoft giving data read through"] == UNPROVEN
    assert metadata["ParishSoft giving read as of"] == "Unavailable"
    assert built.rows[0][7] == MoneyAmount(None)


def test_share_wording_beyond_a_spreadsheet_cell_continues_in_later_rows():
    """A hundred options with long Other text never truncate silently in XLSX."""
    from openpyxl import load_workbook

    # Other text the spreadsheet cannot store as is: XML carries neither a
    # noncharacter nor a bare backslash, so the writer spells each as an escape
    # up to six characters long, and the cells are packed by that length.
    shares = [
        {"label": f"Option {index}", "text": f"{index}:" + "￾\\" * 995}
        for index in range(17)
    ]
    built = document([row(shares=shares), row(family_duid=2)])
    # Each entry stores as about eight thousand characters: four per cell.
    assert built.item_count == 2 and len(built.rows) == 6
    assert [cell[2] for cell in built.rows] == ["1234567"] * 5 + ["2"]
    # A continuation row carries the Family and the wording only.
    assert built.rows[1][3:6] == ("", "", "") and built.rows[1][7:] == ("",) * 6
    assert built.rows[1][6].startswith("(continued) Option ")
    expected = visible_text("; ".join(f"{s['label']}: {s['text']}" for s in shares))
    # Every character survives a workbook round trip, in order, in the
    # writer's own spelling, and no stored cell exceeds the maximum.
    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    sheet = load_workbook(io.BytesIO(output.getvalue()))["Financial stewardship detail"]
    cells = [str(sheet.cell(index, 7).value) for index in range(HEAD + 1, HEAD + 6)]
    assert all(len(cell) <= 32_767 for cell in cells)
    # No row is tall enough for them, so each begins with the line that says so.
    note = LONG_TEXT.format("PDF or the CSV") + "\n"
    assert all(cell.startswith(note) for cell in cells)
    cells = [cell.removeprefix(note) for cell in cells]
    assert "; ".join(cell.removeprefix("(continued) ") for cell in cells) == expected
    # The CSV lays out the same six rows, with the continuation cells in the
    # share column and nothing in the money columns.
    output = io.BytesIO()
    render_information(built, output, format="csv")
    records = csv_table(output)
    assert tuple(records[0]) == built.headings
    data = records[1:]
    assert len(data) == 6 and [item[2] for item in data] == [c[2] for c in built.rows]
    assert data[1][6].startswith("(continued) ") and data[1][3] == data[1][4] == ""
    output = io.BytesIO()
    render_information(built, output, format="pdf")
    assert output.getvalue().startswith(b"%PDF")
    # The PDF joins each continuation to its Family's one card.
    from parishkit.stewardship.reports.information_rendering import (
        information_records,
    )

    _, first, second = information_records(built)
    assert first.title == "Example <Family> (DUID 1234567)"
    shares = [value for label, value in first.fields if label == "Share methods"]
    assert len(shares) == 5 and shares[1].startswith("(continued) ")
    assert second.title == "Example <Family> (DUID 2)"
    # A long share label is a wrapped metadata value, so the PDF still renders.
    long = row(shares=[{"label": "L" * 150, "text": ""}])
    shaped = result([long])
    shaped["summary"]["shares"] = [("L" * 150, 1)]
    output = io.BytesIO()
    render_information(
        financial_document(
            shaped,
            PARAMETERS,
            parish_name="Sample Parish",
            requested_at=MOMENT,
            timezone="UTC",
        ),
        output,
        format="pdf",
    )
    assert output.getvalue().startswith(b"%PDF")


def test_an_incomplete_capture_is_refused():
    """A document is the whole result or nothing; a page can never masquerade."""
    partial = result([row()])
    partial["total"] = 2
    with pytest.raises(ValueError):
        financial_document(
            partial,
            PARAMETERS,
            parish_name="Sample Parish",
            requested_at=MOMENT,
            timezone="UTC",
        )
    with pytest.raises(ValueError):
        document([row(submitted_at=MOMENT.replace(tzinfo=None))])


@pytest.mark.parametrize("format", ["csv", "xlsx", "pdf"])
def test_every_format_renders_from_one_document(format):
    """The shared renderer carries headings and rows into each file, and the
    report information into the XLSX and PDF."""
    output = io.BytesIO()
    render_information(document([row()]), output, format=format)
    body = output.getvalue()
    assert body.startswith(
        {"csv": BOM_UTF8 + b"Report,", "xlsx": b"PK", "pdf": b"%PDF"}[format]
    )
    if format == "csv":
        text = body.decode("utf-8-sig")
        # CSV money is the canonical amount (#388 L5).
        assert "Example <Family>" in text and ",1234.50," in text
        assert ",1200.00," in text
        # The table, under the header block (R59 on #2324): no other report
        # information is in the CSV (#966).
        assert text.startswith(
            "Report,Financial stewardship detail\r\n"
            "Families counted,In this campaign today\r\n"
        )
        assert "Total annual pledges" not in text
        assert "$" not in text


def test_comparison_headings_match_the_page():
    """CSV and XLSX head the ParishSoft columns with the page's labels (#404)
    and its comparison years (#932).

    The page groups the two under one ParishSoft heading (#1544), so its
    Pledged and Contributed headings, read under it, say what each export
    heading says.
    """
    from pathlib import Path

    from openpyxl import load_workbook

    import parishkit.stewardship.accounts as accounts

    labels = ["ParishSoft pledged", "ParishSoft contributed"]
    assert list(HEADINGS[7:9]) == labels
    assert not any(heading.startswith("Source") for heading in HEADINGS)
    # The sample period runs July 2025 to June 2026, as the page words it.
    expected = [f"{label} (2025–2026)" for label in labels]
    assert list(document([row()]).headings[7:9]) == expected
    # Only those two headings change; a one-year period names one year.
    single = headings("2026-01-01", "2026-12-31")
    assert single[7:9] == ("ParishSoft pledged (2026)", "ParishSoft contributed (2026)")
    # "ParishSoft status" (#1216) keeps its own heading.
    assert single[:7] + single[9:] == HEADINGS[:7] + HEADINGS[9:]
    assert headings("", "") is HEADINGS
    output = io.BytesIO()
    render_information(document([row()]), output, format="csv")
    header = csv_table(output)[0]
    assert header[7:9] == expected
    output = io.BytesIO()
    render_information(document([row()]), output, format="xlsx")
    sheet = load_workbook(io.BytesIO(output.getvalue()))["Financial stewardship detail"]
    assert [sheet["H5"].value, sheet["I5"].value] == expected
    template = (
        Path(accounts.__file__).parent / "templates/stewardship/financial-report.html"
    ).read_text(encoding="utf-8")
    for heading in ("ParishSoft", "Pledged", "Contributed"):
        assert f'{{% translate "{heading}" %}}' in template
    # The stopgap About sentence mapping the old export names is gone.
    assert "Source pledged" not in template
    # The unavailable-giving note says what the page's notice says.
    shared = (
        "the latest giving data read from ParishSoft is not confirmed complete "
        "for this campaign's comparison period. Unavailable does not mean zero."
    )
    assert shared in template and shared in UNPROVEN


def money_document():
    """Ordinary, zero, one-cent, negative, unavailable and oversized amounts."""
    return document(
        [
            row(),
            row(
                family_duid=2,
                annual=MoneyAmount(0),
                installment=MoneyAmount(None),
                source_pledge=MoneyAmount(-5000),
                source_contributions=MoneyAmount(None),
            ),
            # Seventeen significant digits: more than Excel can hold exactly.
            row(
                family_duid=3,
                annual=MoneyAmount(1),
                installment=MoneyAmount(1),
                source_pledge=MoneyAmount(12345678901234567),
            ),
        ]
    )


def test_xlsx_money_cells_are_exact_summable_numbers():
    """Known money is a dollar-formatted number; absence is never a zero."""
    from decimal import Decimal

    from openpyxl import load_workbook

    output = io.BytesIO()
    render_information(money_document(), output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    sheet = book["Financial stewardship detail"]
    # Columns C, E, G and H: annual, installment, ParishSoft pledged, contributed.
    for reference, expected in {
        "D2": "1234.50",
        "F2": "102.88",
        "H2": "1200.00",
        "I2": "100.00",
        "D3": "0.00",
        "H3": "-50.00",
        "D4": "0.01",
        "F4": "0.01",
    }.items():
        cell = sheet[shift(reference)]
        assert cell.data_type == "n", reference
        assert cell.number_format == '"$"#,##0.00', reference
        assert Decimal(str(round(float(cell.value), 2))) == Decimal(expected), reference
    # Unavailable stays the word; a missing installment stays blank, never 0;
    # an amount beyond Excel's precision stays exact text.
    assert sheet["I7"].value == "Unavailable" and sheet["I7"].data_type == "s"
    assert sheet["F7"].value is None
    assert sheet["H8"].value == "$123,456,789,012,345.67"
    assert sheet["H8"].data_type == "s"
    metadata = book["Report information"]
    total = next(
        cells[1]
        for cells in metadata.iter_rows()
        if cells[0].value == "Total annual pledges"
    )
    assert total.data_type == "n" and total.number_format == '"$"#,##0.00'
    assert Decimal(str(round(float(total.value), 2))) == Decimal("1234.51")
    book.close()


def test_csv_money_is_the_canonical_amount_and_pdf_keeps_the_page_text():
    """CSV writes plain signed decimals; PDF still writes the page's text."""
    from parishkit.stewardship.reports.information_rendering import (
        information_records,
    )

    from .test_information_rendering import card_text

    built = money_document()
    output = io.BytesIO()
    render_information(built, output, format="csv")
    records = csv_table(output)
    first, second, third = records[1:]
    assert first[3:9] == [
        "1234.50",
        "Monthly",
        "102.88",
        "Online giving; Another way: Stock gift",
        "1200.00",
        "100.00",
    ]
    # A negative amount is a plain signed decimal, with no apostrophe; an
    # unavailable amount stays the word and an absent one blank (#388 L5).
    assert (second[3], second[5], second[7], second[8]) == (
        "0.00",
        "",
        "-50.00",
        "Unavailable",
    )
    # Beyond Excel's digits too: the exact amount, never rounded.
    assert third[7] == "123456789012345.67"
    # The report total is not a CSV column (#966); it is in the XLSX's
    # report information and the PDF's report card.
    assert "Total annual pledges" not in records[0]
    lines = [
        f"{label}: {text}" for label, text in card_text(information_records(built))
    ]
    assert "Annual pledge: $1,234.50" in lines
    # A card wraps the long heading ("ParishSoft pledged (2025–2026)") onto
    # a second label line (#929); the value sits beside its first line.
    at = lines.index("ParishSoft pledged : -$50.00")
    assert lines[at + 1] == "(2025–2026): "
    assert "Total annual pledges: $1,234.51" in lines


def test_xlsx_money_is_accurate_to_the_cent_despite_doubles():
    """A spreadsheet number is a double: exact cents survive, not exact digits."""
    from decimal import Decimal

    from openpyxl import load_workbook

    amounts = {"D2": 9757, "F2": 82381, "H2": 1, "I2": -9757}
    built = document(
        [
            row(
                annual=MoneyAmount(amounts["D2"]),
                installment=MoneyAmount(amounts["F2"]),
                source_pledge=MoneyAmount(amounts["H2"]),
                source_contributions=MoneyAmount(amounts["I2"]),
            )
        ]
    )
    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    sheet = book["Financial stewardship detail"]
    for reference, cents in amounts.items():
        cell = sheet[shift(reference)]
        exact = MoneyAmount(cents).decimal
        assert cell.data_type == "n", reference
        # Read back, the stored double rounds to the exact cent.
        assert Decimal(str(round(float(cell.value), 2))) == exact, reference
    book.close()


@pytest.mark.parametrize("value, cell", [(True, "Yes"), (False, "No"), (None, "")])
def test_entered_by_staff_is_yes_no_or_blank_for_an_older_capture(value, cell):
    """Staff entry for the current response (#794); old captures stay blank.

    ``shape_result`` gives an older capture's row (no marker) None, which
    renders blank, never No. The column follows First response, as on the
    page, and comes before Edited on Pledges (#2196).
    """
    built = document([row(staff_entered=value)])
    assert built.headings[-3:-1] == ("First response", "Entered by Staff")
    assert built.rows[0][-2] == cell


@pytest.mark.parametrize("value, cell", [(True, "Yes"), (False, "No"), (None, "")])
def test_edited_on_pledges_is_yes_no_or_blank_for_an_older_capture(value, cell):
    """Whether a reviewer's Edit is in force (#2196); old captures stay blank.

    A capture made before migration 0182 has no marker, which ``shape_result``
    gives as None and renders blank, never No. The column is last, after
    Entered by Staff.
    """
    built = document([row(edited=value)])
    assert built.headings[-2:] == ("Entered by Staff", "Edited on Pledges")
    assert built.rows[0][-1] == cell
    # A row built without the key at all (an older shaped row) is blank too.
    older = row()
    del older["edited"]
    assert document([older]).rows[0][-1] == ""
