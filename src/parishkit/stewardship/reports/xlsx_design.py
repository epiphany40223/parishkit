"""The shared look of every Admin portal XLSX workbook.

Writers put their values in the cells exactly as before (``xlsx_cell``
keeps text literal, dates native and money numeric); these helpers only
style what is there:

- ``style_table`` turns a header row and the rows below it into a readable
  table: a bold white-on-accent header, Arial body text, a frozen header (and
  optionally first column), autofilter, light zebra banding, widths fitted to
  the content within limits, and a landscape print setup that repeats the
  header and numbers the pages.
- ``style_details`` gives label/value blocks (the "Report information" sheet,
  a Ministry's details above its table) one label style.
- ``describe`` names the report in the workbook's document properties, and
  dates every sheet's printed footer.

Colors are the Admin portal's (``design_tokens``), in the current palette
(#3012); banding is a conditional format, so no cell gains a formula or a
changed value.
"""

import io
from datetime import UTC, date
from decimal import Decimal
from functools import cache
from typing import NamedTuple

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from parishkit.stewardship.web import dates
from parishkit.stewardship.web.design_tokens import TEAL, current_palette, hex6

from .information_rendering import visible_text, xlsx_cell


def _color(token, palette=TEAL):
    """A design-token color as the six hex digits a workbook stores."""
    return hex6(palette.light[token]).lstrip("#").upper()


FONT_NAME = "Arial"
HEADER_FONT = Font(name=FONT_NAME, size=10, bold=True, color="FFFFFF")
HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="center", wrap_text=True)
BODY_FONT = Font(name=FONT_NAME, size=10, color=_color("ink"))
BODY_ALIGNMENT = Alignment(vertical="top")
WRAP_ALIGNMENT = Alignment(vertical="top", wrap_text=True)
BAND = _color("paper-soft")
BAND_FILL = PatternFill("solid", fgColor=BAND, bgColor=BAND)
RULE_BORDER = Border(bottom=Side("thin", color=_color("border")))

# Fitted column widths (in characters) stay within these limits; longer
# text wraps at the maximum. Only the first rows' text is measured, which is
# plenty to size a column and keeps large workbooks fast.
MIN_WIDTH = 8
MAX_WIDTH = 60
SAMPLE_ROWS = 500
# Points per wrapped line of 10-point Arial, for rows whose height is set.
LINE_HEIGHT = 13.0
# Excel's tallest row, in points; a taller height is invalid in the file.
MAX_ROW_HEIGHT = 409.0
# The author every workbook's document properties name. It is the software,
# not the parish or a person: the same in every deployment, and true of a
# file whose request may have come from any Admin user.
CREATOR = "ParishKit Stewardship"


class AccentStyles(NamedTuple):
    """The styles a palette colours: a table's header and a detail's label."""

    header_fill: PatternFill
    header_border: Border
    label_font: Font
    label_fill: PatternFill


@cache
def accent_styles(palette):
    """``palette``'s styles, made once: every cell of a kind shares them."""
    strong = _color("accent-strong", palette)
    return AccentStyles(
        header_fill=PatternFill("solid", fgColor=_color("accent", palette)),
        header_border=Border(bottom=Side("medium", color=strong)),
        label_font=Font(name=FONT_NAME, size=10, bold=True, color=strong),
        label_fill=PatternFill("solid", fgColor=_color("accent-soft", palette)),
    )


def _length(value):
    """The widest line of a cell's displayed text, in characters."""
    if value is None:
        return 0
    if hasattr(value, "year"):
        return 19  # a date-time in Excel's built-in format
    if isinstance(value, Decimal):
        return len(f"{value:,.2f}") + 1  # an amount, as MONEY_FORMAT shows it
    return max(len(line) for line in str(value).split("\n"))


def _must_fit(value):
    """Whether Excel shows ``####`` for ``value`` in too narrow a column.

    It does for a number or a date; text only wraps or runs on.
    """
    return isinstance(value, int | Decimal | date)


def style_table(
    sheet,
    *,
    header_row=1,
    widths=None,
    freeze_first_column=False,
    title=None,
):
    """Style one table whose headings are in ``header_row``; data below it.

    ``widths`` maps a heading to a fixed width for known long-text columns;
    every other column fits its heading, its first ``SAMPLE_ROWS`` values and
    every number and date (``_must_fit``) within ``MIN_WIDTH``..``MAX_WIDTH``.
    A column that hits the maximum wraps.
    ``title`` (the report name) goes in the printed page header.
    """
    widths = widths or {}
    accent = accent_styles(current_palette())
    last_row = max(sheet.max_row, header_row)
    last_column = sheet.max_column
    fitted = {}
    for column in range(1, last_column + 1):
        heading = sheet.cell(header_row, column)
        heading.font = HEADER_FONT
        heading.fill = accent.header_fill
        heading.border = accent.header_border
        heading.alignment = HEADER_ALIGNMENT
        width = widths.get(heading.value)
        if width is None:
            values = (
                (row, sheet.cell(row, column).value)
                for row in range(header_row + 1, last_row + 1)
            )
            sample = (
                value
                for row, value in values
                if row <= header_row + SAMPLE_ROWS or _must_fit(value)
            )
            # Bold headings run wider; their words may still wrap.
            longest = max(
                [len(word) * 1.15 for word in str(heading.value or "").split()]
                + [_length(value) for value in sample]
            )
            width = min(max(longest + 2, MIN_WIDTH), MAX_WIDTH)
        fitted[column] = width
        sheet.column_dimensions[get_column_letter(column)].width = width
    # Tall enough for the heading that wraps to the most lines.
    lines = max(
        _line_count(sheet.cell(header_row, column).value, fitted[column], 1.15)
        for column in range(1, last_column + 1)
    )
    sheet.row_dimensions[header_row].height = LINE_HEIGHT * max(lines, 2) + 4
    for row in sheet.iter_rows(min_row=header_row + 1, max_row=last_row):
        for cell in row:
            cell.font = BODY_FONT
            # Keep wrapping a writer asked for; wrap any column at the limit.
            wrap = cell.alignment.wrap_text or fitted[cell.column] >= MAX_WIDTH
            cell.alignment = WRAP_ALIGNMENT if wrap else BODY_ALIGNMENT
    end = get_column_letter(last_column)
    if last_row > header_row:
        # Zebra banding as a display rule: values and types stay untouched.
        sheet.conditional_formatting.add(
            f"A{header_row + 1}:{end}{last_row}",
            FormulaRule(formula=["MOD(ROW(),2)=0"], fill=BAND_FILL),
        )
    sheet.freeze_panes = sheet.cell(header_row + 1, 2 if freeze_first_column else 1)
    sheet.auto_filter.ref = f"A{header_row}:{end}{last_row}"
    _print_setup(sheet, title)
    sheet.print_title_rows = f"{header_row}:{header_row}"


def style_details(sheet, rows, *, widths=True, span=None):
    """Style label/value pairs in columns A and B of ``rows`` (1-based).

    ``widths`` sets the usual label and value column widths; a sheet whose
    columns a table below already sized passes False, and ``span`` (that
    table's last column) to merge each value across columns B..``span`` so
    it wraps at the table's width, not column B's. Excel does not fit a
    merged cell's height, so each such row's height is set from its text.
    """
    accent = accent_styles(current_palette())
    for row in rows:
        label, value = sheet.cell(row, 1), sheet.cell(row, 2)
        label.font = accent.label_font
        label.fill = accent.label_fill
        label.alignment = WRAP_ALIGNMENT
        label.border = RULE_BORDER
        value.font = BODY_FONT
        value.alignment = WRAP_ALIGNMENT
        value.border = RULE_BORDER
    if widths:
        sheet.column_dimensions["A"].width = 32
        sheet.column_dimensions["B"].width = 90
    if span and span > 2:
        width = sum(
            sheet.column_dimensions[get_column_letter(column)].width or MIN_WIDTH
            for column in range(2, span + 1)
        )
        for row in rows:
            sheet.merge_cells(
                start_row=row, start_column=2, end_row=row, end_column=span
            )
            lines = _line_count(sheet.cell(row, 2).value, width)
            if lines > 1:
                # Very long text scrolls inside a row at Excel's maximum.
                sheet.row_dimensions[row].height = min(
                    LINE_HEIGHT * lines + 2, MAX_ROW_HEIGHT
                )


def _line_count(value, width, factor=1.0):
    """About how many lines a cell's text wraps to in a ``width`` column.

    Words wrap greedily by character count (``factor`` widens bold text);
    a word longer than the column breaks across lines.
    """
    if value is None:
        return 1
    usable = max(width - 1, 1)
    count = 0
    for paragraph in str(value).split("\n"):
        lines, used = 1, 0.0
        for word in paragraph.split():
            length = len(word) * factor
            if used and used + 1 + length > usable:
                lines, used = lines + 1, 0.0
            used += (1 if used else 0) + length
            while used > usable:
                lines, used = lines + 1, used - usable
        count += lines
    return max(count, 1)


def style_information(sheet, *, title=None):
    """The shared "Report information" sheet: labeled rows, printed portrait."""
    style_details(sheet, range(1, sheet.max_row + 1))
    _print_setup(sheet, title, landscape=False)


def _print_setup(sheet, title, *, landscape=True):
    """Fit one page wide, title the page header and number the pages."""
    sheet.page_setup.orientation = "landscape" if landscape else "portrait"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.print_options.gridLines = False
    if title:
        # "&&" is a literal ampersand in a header; "&B" toggles bold.
        sheet.oddHeader.left.text = "&B" + str(title).replace("&", "&&")
    sheet.oddHeader.right.text = "&A"
    sheet.oddFooter.center.text = "Page &P of &N"


def describe(book, title, *, created=None, made="Downloaded"):
    """Name the report in ``book``'s document properties (#926).

    Excel's File > Info and file browsers show these; without them every
    workbook claims to be an untitled file by "openpyxl". ``created`` is
    the report's request or download time, so a retried rendering of one
    request states the same creation time, as a PDF's CreationDate does.
    openpyxl itself stamps Modified with the time the file is saved.

    That time is also in every sheet's printed footer, after ``made`` ("Requested"
    for a report whose details give its request time): a printed table says
    how old it is without its "Report information" sheet (#4239). It is in the
    parish's zone (``dates.lent_zone``), since paper passes from hand to hand.
    """
    properties = book.properties
    # A parish-configured label can hold characters XML cannot store.
    properties.title = visible_text(str(title))
    properties.creator = properties.lastModifiedBy = CREATOR
    if created is not None:
        # The file stores a UTC time; openpyxl wants it without a zone.
        properties.created = created.astimezone(UTC).replace(tzinfo=None)
        stamp = f"{made} {dates.format_instant(created, dates.lent_zone())}"
        for sheet in book.worksheets:
            sheet.oddFooter.left.text = stamp


def table_workbook(
    headings,
    rows,
    *,
    sheet_title,
    freeze_first_column=False,
    information=None,
    created=None,
    wrap_lines=False,
):
    """One styled sheet of ``headings`` over ``rows``, as XLSX bytes.

    For downloads whose CSV is exactly a header row plus rows (Census
    changes, System logs): the workbook holds the same columns, written
    through ``xlsx_cell`` so text stays literal (a typed "=..." is never a
    formula), then styled with ``style_table``. ``sheet_title`` names the
    sheet, the printed page header and the workbook. ``information`` (label,
    value) pairs, when given, become the shared "Report information" sheet
    after the table; ``created`` is the workbook's creation time
    (``describe``). ``wrap_lines`` shows a cell's several lines as lines.
    """
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_title
    for row_number, values in enumerate((headings, *rows), start=1):
        for column, value in enumerate(values, start=1):
            cell = xlsx_cell(sheet, row_number, column, value)
            if wrap_lines and isinstance(value, str) and "\n" in value:
                # ``style_table`` keeps the wrapping a writer asked for.
                cell.alignment = WRAP_ALIGNMENT
    style_table(sheet, freeze_first_column=freeze_first_column, title=sheet_title)
    if information:
        details = book.create_sheet("Report information")
        for row_number, values in enumerate(information, start=1):
            for column, value in enumerate(values, start=1):
                xlsx_cell(details, row_number, column, value)
        style_information(details, title=sheet_title)
    describe(book, sheet_title, created=created)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()
