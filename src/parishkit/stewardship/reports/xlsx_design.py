"""The shared look of every Admin portal XLSX workbook.

Writers put their values in the cells exactly as before (``xlsx_cell``
keeps text literal, dates native and money numeric); these helpers only
style what is there:

- ``style_table`` turns a header row and the rows below it into a readable
  table: a bold white-on-accent header, Arial body text, a frozen header (and
  optionally first column), autofilter, light zebra banding, widths fitted to
  the content within limits, text that wraps, and a landscape print setup that
  repeats the header and numbers the pages.
- ``style_details`` gives label/value blocks (the "Report information" sheet,
  a Ministry's details above its table) one label style.
- ``describe`` names the report in the workbook's document properties, and
  dates every sheet's printed footer.

Colors are the Admin portal's (``design_tokens``), in the current palette
(#3012); banding is a conditional format, so no cell gains a formula or a
changed value.
"""

import io
from datetime import UTC
from decimal import Decimal
from functools import cache
from typing import NamedTuple
from unicodedata import category, east_asian_width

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

# Fitted column widths (in Excel's unit, about one digit) stay within these
# limits; longer text wraps at the maximum.
MIN_WIDTH = 8
MAX_WIDTH = 60
# As wide as a column gets for a text too long for the tallest row: wide
# enough for some 3,600 letters, while the sheet still prints one page wide.
LONG_WIDTH = 120
# Points per wrapped line of 10-point Arial, for rows whose height is set.
LINE_HEIGHT = 13.0
# Excel's tallest row, in points; a taller height is invalid in the file.
MAX_ROW_HEIGHT = 409.0
# The most lines such a row shows.
MAX_LINES = int(MAX_ROW_HEIGHT // LINE_HEIGHT)
# The most characters a cell holds; openpyxl drops the rest without a word.
CELL_CHARACTERS = 32_767
# What a cell begins with when no row is tall enough for its text (#4340).
# "May": lines are counted generously, and LibreOffice has no tallest row.
LONG_TEXT = "The end of this long text may not show here. Read all of it in the {}."
# The files that it names, where a report has both: the site makes no PDF of a
# very long list (#4343).
PDF_OR_CSV = "PDF or the CSV"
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


class _CharacterWidths(dict):
    """How wide 10-point Arial draws each character, in the unit of a column.

    Rounded up into a few classes, so a text never needs more than is counted:
    a name in capitals is half as wide again as the same name in small letters
    (#4340). Each character is looked up once.
    """

    NARROW = frozenset(" !'(),-./:;I[\\]`fijlrt|")
    WIDE = frozenset("MW@%æœÆŒ—…™")

    def __missing__(self, character):
        """Class a character on first sight."""
        kind = category(character)
        if character in self.NARROW:
            width = 0.65
        elif "\u0370" <= character <= "\u052f" and kind in {"Lu", "Ll"}:
            width = 2.0 if kind == "Lu" else 1.6  # Greek and Cyrillic run wide
        elif character in self.WIDE or east_asian_width(character) in "WF":
            width = 2.0
        elif kind == "Lu" or character in "mw&":
            width = 1.5
        elif kind in {"Mn", "Me", "Cf"}:
            width = 0.0  # an accent on the letter before it, or invisible
        else:
            width = 1.1
        self[character] = width
        return width


_CHARACTER_WIDTHS = _CharacterWidths()


def _text_width(text):
    """The width of one line of text, in the unit of a column's width."""
    return sum(map(_CHARACTER_WIDTHS.__getitem__, text))


def _length(value):
    """The widest line of a cell's displayed text, in a column's unit."""
    if value is None:
        return 0
    if hasattr(value, "year"):
        return 19  # a date-time in Excel's built-in format
    if isinstance(value, Decimal):
        return len(f"{value:,.2f}") + 1  # an amount, as MONEY_FORMAT shows it
    return max(map(_text_width, str(value).split("\n")))


def _too_long(texts, width):
    """The ``texts`` that no row can show whole in a ``width`` column."""
    return {t for t in texts if _line_count(t, width, limit=MAX_LINES) > MAX_LINES}


def _fit_texts(cells, width, whole_in):
    """Give a column's wrapped texts room; return the column's width.

    ``cells`` are those whose text may need more than one line in ``width``.
    Excel hides what its tallest row can't show (#4340). So a text too long
    for that widens the column, up to ``LONG_WIDTH`` and only where it helps. A
    text that is still too long gets a first line that says so and names the
    file that has it whole. That line is left out where the cell couldn't hold
    it and all of the text.
    """
    long = _too_long({cell.value for cell in cells}, width)
    if not long:
        return width
    never = _too_long(long, LONG_WIDTH)
    if any(text.count("\n") < MAX_LINES for text in never):
        width = LONG_WIDTH  # shows more of a text, if not all
    elif long - never:
        width = next(
            step
            for step in range(70, LONG_WIDTH + 1, 10)
            if step > width and not _too_long(long - never, step)
        )
    note = LONG_TEXT.format(whole_in) + "\n"
    for cell in cells:
        if cell.value in never and len(note) + len(cell.value) <= CELL_CHARACTERS:
            cell.value = note + cell.value
            cell.data_type = "s"
    return width


def style_table(
    sheet,
    *,
    header_row=1,
    widths=None,
    freeze_first_column=False,
    title=None,
    whole_in=PDF_OR_CSV,
):
    """Style one table whose headings are in ``header_row``; data below it.

    ``widths`` maps a heading to a fixed width for known long-text columns;
    every other column fits its heading and all its values within
    ``MIN_WIDTH``..``MAX_WIDTH``. Every text wraps, or the next filled cell
    would hide its end (#4340). A data row gets no height: Excel and LibreOffice
    fit it when they open the file, and a height of its own would stay in place
    when somebody sorts the rows, and cut the text that moves there.
    ``whole_in`` is the report's file that shows a text too long for any row
    (``_fit_texts``). ``title`` (the report name) goes in the printed page header.
    """
    widths = widths or {}
    accent = accent_styles(current_palette())
    last_row = max(sheet.max_row, header_row)
    last_column = sheet.max_column
    fitted = {}
    rows = list(sheet.iter_rows(min_row=header_row + 1, max_row=last_row))
    for column in range(1, last_column + 1):
        heading = sheet.cell(header_row, column)
        heading.font = HEADER_FONT
        heading.fill = accent.header_fill
        heading.border = accent.header_border
        heading.alignment = HEADER_ALIGNMENT
        cells = [row[column - 1] for row in rows]
        texts = [cell for cell in cells if isinstance(cell.value, str)]
        # A text that comes back in many rows is measured once.
        lengths = {text: _length(text) for text in {cell.value for cell in texts}}
        width = widths.get(heading.value)
        if width is None:
            # Bold headings run wider; their words may still wrap.
            words = str(heading.value or "").split()
            longest = max(
                [_text_width(word) * 1.15 for word in words]
                + list(lengths.values())
                + [_length(c.value) for c in cells if not isinstance(c.value, str)]
            )
            width = min(max(longest + 2, MIN_WIDTH), MAX_WIDTH)
        width = _fit_texts(
            [
                cell
                for cell in texts
                if "\n" in cell.value or lengths[cell.value] > width - 1
            ],
            width,
            whole_in,
        )
        fitted[column] = width
        sheet.column_dimensions[get_column_letter(column)].width = width
    # Tall enough for the heading that wraps to the most lines.
    lines = max(
        _line_count(sheet.cell(header_row, column).value, fitted[column], 1.15)
        for column in range(1, last_column + 1)
    )
    sheet.row_dimensions[header_row].height = LINE_HEIGHT * max(lines, 2) + 4
    for row in rows:
        for cell in row:
            cell.font = BODY_FONT
            # A number or a date never wraps; its column is wide enough.
            text = isinstance(cell.value, str)
            cell.alignment = WRAP_ALIGNMENT if text else BODY_ALIGNMENT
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


def _line_count(value, width, factor=1.0, *, limit=None):
    """About how many lines a cell's text wraps to in a ``width`` column.

    Words wrap greedily by their width (``factor`` widens bold text); a
    word longer than the column breaks across lines, and counts one more, since
    Excel may break it early, after a hyphen. Counting stops above ``limit``.
    """
    if value is None:
        return 1
    usable = max(width - 1, 1)
    space = _CHARACTER_WIDTHS[" "]
    count = 0
    for paragraph in str(value).split("\n"):
        lines, used = 1, 0.0
        for word in paragraph.split():
            if limit is not None and count + lines > limit:
                return count + lines
            length = _text_width(word) * factor
            if length > usable:
                lines += 1
            if used and used + space + length > usable:
                lines, used = lines + 1, 0.0
            used += (space if used else 0) + length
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
    whole_in=PDF_OR_CSV,
):
    """One styled sheet of ``headings`` over ``rows``, as XLSX bytes.

    For downloads whose CSV is exactly a header row plus rows (Census
    changes, System logs): the workbook holds the same columns, written
    through ``xlsx_cell`` so text stays literal (a typed "=..." is never a
    formula), then styled with ``style_table``. ``sheet_title`` names the
    sheet, the printed page header and the workbook. ``information`` (label,
    value) pairs, when given, become the shared "Report information" sheet
    after the table; ``created`` is the workbook's creation time
    (``describe``) and ``whole_in`` the report's file for a text too long for
    a cell (``style_table``).
    """
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_title
    for row_number, values in enumerate((headings, *rows), start=1):
        for column, value in enumerate(values, start=1):
            xlsx_cell(sheet, row_number, column, value)
    style_table(
        sheet,
        freeze_first_column=freeze_first_column,
        title=sheet_title,
        whole_in=whole_in,
    )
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
