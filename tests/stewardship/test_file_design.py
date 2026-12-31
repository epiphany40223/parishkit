"""The shared look of Admin portal PDF and XLSX files (#926).

Styling only: these tests pin the design (header styles, frozen panes,
widths, print setup, the PDF page frame) so a writer cannot drift from it,
while each format's own tests keep pinning the values.
"""

import io
import random
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from threading import Barrier, Lock
from time import sleep
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.test import RequestFactory
from openpyxl import Workbook, load_workbook

from parishkit.stewardship.accounts import branding_context
from parishkit.stewardship.pipeline import Decision, Placement, Stage
from parishkit.stewardship.reports import charts, pdf_design, xlsx_design
from parishkit.stewardship.reports.census_changes import HEADINGS, census_xlsx
from parishkit.stewardship.reports.directory_documents import TESTING_NOTE
from parishkit.stewardship.reports.directory_rendering import (
    address_blocks,
    directory_frame,
    directory_table,
    render_directory,
    table_rows,
)
from parishkit.stewardship.reports.file_filters import filters_and_sort
from parishkit.stewardship.reports.information_rendering import (
    information_pdf,
    information_records,
    information_xlsx,
)
from parishkit.stewardship.reports.limitations import limitations_xlsx, shape_result
from parishkit.stewardship.reports.spreadsheets import participation_xlsx
from parishkit.stewardship.web import dates

from .participation_samples import document as participation
from .test_directory_rendering import document as directory
from .test_directory_rendering import item as family
from .test_information_rendering import document as information
from .test_limitations_report import result as limitations_result
from .test_participation_rendering import summary

# --- XLSX -----------------------------------------------------------------


def assert_styled_table(sheet, header_row=1, *, first_column=False):
    """One table sheet carries the whole shared table style."""
    heading = sheet.cell(header_row, 1)
    assert heading.font.b and heading.font.name == "Arial"
    assert heading.font.color.rgb.endswith("FFFFFF")
    assert heading.fill.fgColor.rgb.endswith("115E56")
    assert heading.border.bottom.style == "medium"
    assert heading.alignment.wrap_text
    if sheet.max_row > header_row:
        body = sheet.cell(header_row + 1, 1)
        assert body.font.name == "Arial" and not body.font.b
        assert body.alignment.vertical == "top"
        # Zebra banding is a display rule, never a cell formula or value.
        [rule] = [
            rule for ranges in sheet.conditional_formatting for rule in ranges.rules
        ]
        assert rule.formula == ["MOD(ROW(),2)=0"]
    assert sheet.freeze_panes == f"{'B' if first_column else 'A'}{header_row + 1}"
    assert sheet.auto_filter.ref.startswith(f"A{header_row}:")
    assert sheet.print_title_rows == f"${header_row}:${header_row}"
    assert sheet.page_setup.orientation == "landscape"
    assert sheet.page_setup.fitToWidth == 1 and sheet.page_setup.fitToHeight == 0
    assert sheet.oddFooter.center.text == "Page &P of &N"
    for column in range(1, sheet.max_column + 1):
        letter = sheet.cell(header_row, column).column_letter
        width = sheet.column_dimensions[letter].width
        assert xlsx_design.MIN_WIDTH <= width <= 70


def assert_information_sheet(sheet):
    """The shared "Report information" style: teal-tinted labels, wrapped values."""
    label, value = sheet["A1"], sheet["B1"]
    assert label.font.b and label.fill.fgColor.rgb.endswith("E4F0EE")
    assert value.alignment.wrap_text and not value.font.b
    assert sheet.column_dimensions["A"].width == 32
    assert sheet.page_setup.orientation == "portrait"


def test_style_table_fits_widths_wraps_long_text_and_keeps_values():
    """Widths fit the content within limits; values and types are untouched."""
    book = Workbook()
    sheet = book.active
    when = datetime(2026, 10, 9, 9, 30)
    rows = [
        ("ID", "Long notes", "When"),
        ("7", "word " * 40, when),
        ("8", "short", when),
    ]
    for values in rows:
        sheet.append(values)
    xlsx_design.style_table(sheet, freeze_first_column=True, title="R&D list")
    assert_styled_table(sheet, first_column=True)
    assert sheet.column_dimensions["A"].width == xlsx_design.MIN_WIDTH
    assert sheet.column_dimensions["B"].width == xlsx_design.MAX_WIDTH
    assert sheet["B2"].alignment.wrap_text and sheet["A2"].alignment.wrap_text
    assert not sheet["C2"].alignment.wrap_text
    assert 19 <= sheet.column_dimensions["C"].width < xlsx_design.MAX_WIDTH
    assert sheet.auto_filter.ref == "A1:C3"
    # A literal ampersand in a title cannot become a header control code.
    assert sheet.oddHeader.left.text == "&BR&&D list"
    assert [tuple(row) for row in sheet.iter_rows(values_only=True)] == rows
    # Two heading lines fit the default height.
    assert sheet.row_dimensions[1].height == 2 * xlsx_design.LINE_HEIGHT + 4


def test_heading_row_grows_with_its_wrapped_lines():
    """A heading that wraps to more lines than two gets a taller row."""
    book = Workbook()
    sheet = book.active
    sheet.append(("ID", "Approximate installment amount per scheduled gift"))
    sheet.append(("7", "x"))
    xlsx_design.style_table(sheet)
    width = sheet.column_dimensions["B"].width
    lines = xlsx_design._line_count(sheet["B1"].value, width, 1.15)
    assert lines > 2
    assert sheet.row_dimensions[1].height == lines * xlsx_design.LINE_HEIGHT + 4


def saved(writer, *arguments):
    """Render a workbook through a writer that takes an output stream."""
    output = io.BytesIO()
    writer(*arguments, output)
    return load_workbook(io.BytesIO(output.getvalue()))


def test_information_and_directory_workbooks_share_the_style():
    """Information and a directory both lead with, and freeze, their Family."""
    book = saved(information_xlsx, information(count=3, text="Short"))
    assert_styled_table(book["Information"], first_column=True)
    # Submitted text (column J, after Stage, #4321) gets the wide
    # free-text column.
    assert book["Information"].column_dimensions["J"].width == 70
    assert_information_sheet(book["Report information"])
    output = io.BytesIO()
    render_directory(directory([family()]), output, format="xlsx")
    book = load_workbook(output)
    assert_styled_table(book["Families"], first_column=True)
    assert_information_sheet(book["Report information"])


def test_detail_values_span_their_table_and_stop_at_excels_tallest_row():
    """Details above a table use the label style; each value spans the
    table's width rather than wrapping in column B, and a very long one is
    clamped to Excel's 409-point row limit."""
    book = Workbook()
    sheet = book.active
    sheet["A1"], sheet["B1"] = "Ministry", "Choir"
    sheet["A2"], sheet["B2"] = "Chairs", "Q" * 30000
    xlsx_design.style_details(sheet, range(1, 3), widths=False, span=5)
    assert sheet["A1"].fill.fgColor.rgb.endswith("E4F0EE") and sheet["A1"].font.b
    merged = {str(cells) for cells in sheet.merged_cells.ranges}
    assert merged == {"B1:E1", "B2:E2"}
    assert sheet.row_dimensions[2].height == xlsx_design.MAX_ROW_HEIGHT


def census(result):
    """The Census changes workbook of ``result``, downloaded at a fixed time."""
    return census_xlsx(
        result,
        ZoneInfo("UTC"),
        parish="P",
        campaign="C",
        as_of=datetime(2026, 10, 5, 14, tzinfo=UTC),
    )


def test_participation_census_and_limitations_workbooks_share_the_style():
    """The previously unstyled census and Limitations workbooks match the rest."""
    book = saved(participation_xlsx, replace(participation(), summary=summary()))
    assert book.sheetnames == ["Summary", "Daily participation", "Report information"]
    # Each table sits under the file's header block (R59 on #2324), whose
    # label/value rows share the details style.
    for name in ("Summary", "Daily participation"):
        assert_styled_table(book[name], header_row=5)
        assert book[name]["A2"].font.b and book[name]["A2"].value == "Families counted"
    assert_information_sheet(book["Report information"])
    row = dict(
        family_name="Example",
        family_duid=10,
        who="Alex Example",
        member_duid=101,
        field="email",
        label="Email",
        id="1",
        parishsoft_now="old@example.org",
        baseline="old@example.org",
        family_answer="new@example.org",
        edited="",
        route_label="Staff update",
        placement=Placement(Stage.READY_TO_UPDATE, Decision.ACCEPTED),
        stage_label="Ready to update",
        submitted_at=datetime(2026, 10, 5, 14, tzinfo=UTC),
    )
    book = load_workbook(io.BytesIO(census({"rows": [row]})))
    sheet = book["Census changes"]
    assert tuple(cell.value for cell in sheet[1]) == HEADINGS
    assert_styled_table(sheet, first_column=True)
    assert book.sheetnames == ["Census changes", "Report information"]
    assert_information_sheet(book["Report information"])
    shaped = shape_result(limitations_result())
    book = load_workbook(
        io.BytesIO(
            limitations_xlsx(
                shaped,
                ZoneInfo("UTC"),
                parish="P",
                campaign="C",
                as_of=datetime(2026, 10, 5, 14, tzinfo=UTC),
            )
        )
    )
    for title in ("Members", "Families"):
        assert_styled_table(book[title], first_column=True)


def test_every_workbook_names_its_report_in_its_properties():
    """Each XLSX's document properties carry its title, author and request time.

    Excel's File > Info shows them; openpyxl's defaults were an untitled
    file by "openpyxl" created whenever it was rendered. Queued reports
    state their request time, so every retried rendering agrees with the
    PDF's CreationDate; Census changes and System logs state their
    download time.
    """
    output = io.BytesIO()
    render_directory(directory([family()]), output, format="xlsx")
    for document, body in (
        (information(count=1), saved(information_xlsx, information(count=1))),
        (directory([family()]), load_workbook(output)),
    ):
        properties = body.properties
        assert properties.title == document.title
        assert properties.creator == properties.lastModifiedBy == xlsx_design.CREATOR
        assert properties.created == document.requested_at.astimezone(UTC).replace(
            tzinfo=None
        )
    document = participation()
    properties = saved(participation_xlsx, document).properties
    assert properties.title == f"Family participation — {document.scope_label}"
    assert properties.creator == xlsx_design.CREATOR
    assert properties.created == document.requested_at.astimezone(UTC).replace(
        tzinfo=None
    )
    book = load_workbook(io.BytesIO(census({"rows": []})))
    assert book.properties.title == "Census changes"
    assert book.properties.creator == xlsx_design.CREATOR
    assert book.properties.created == datetime(2026, 10, 5, 14)


def test_every_printed_sheet_says_when_the_file_was_made():
    """The footer of each sheet has the time beside the page number (#4239), in
    the parish's zone and date format, and in UTC when no parish is known."""
    with dates.using_zone("America/New_York"), dates.using("eu_long"):
        book = load_workbook(io.BytesIO(census({"rows": []})))
    assert len(book.worksheets) == 2
    for sheet in book.worksheets:
        assert sheet.oddFooter.left.text == "Downloaded 5 October 2026, 10:00 EDT"
        assert sheet.oddFooter.center.text == "Page &P of &N"
    book = load_workbook(io.BytesIO(census({"rows": []})))
    footer = book.active.oddFooter.left.text
    assert footer == "Downloaded October 5, 2026 at 2:00 PM UTC"
    # A report whose details give its request time says that word.
    document = information(count=1)
    stamp = dates.format_instant(document.requested_at, "UTC")
    for made in (
        saved(information_xlsx, document),
        saved(participation_xlsx, participation()),
    ):
        assert all(sheet.oddFooter.left.text.startswith("Requested ") for sheet in made)
    book = saved(information_xlsx, document)
    assert book.active.oddFooter.left.text == f"Requested {stamp}"


def test_a_request_lends_its_parishs_zone_only_when_asked(monkeypatch):
    """The middleware lends the zone lazily, and takes it back afterwards."""
    asked, seen = [], []
    parish = SimpleNamespace(timezone="America/Denver", date_format="iso")
    monkeypatch.setattr(
        branding_context, "display_parish", lambda request: asked.append(1) or parish
    )

    def request(view):
        """Answer one request with ``view``."""
        branding_context.DateFormatMiddleware(view)(RequestFactory().get("/"))

    request(lambda _: None)
    assert asked == []
    request(lambda _: seen.append(dates.lent_zone()))
    assert seen == ["America/Denver"] and dates.lent_zone() == "UTC"


def test_describe_escapes_what_xml_cannot_store():
    """A parish label with a control character still saves as a title."""
    book = Workbook()
    xlsx_design.describe(book, "Active\x0bFamilies")
    output = io.BytesIO()
    book.save(output)
    assert load_workbook(output).properties.title == "Active\\u000bFamilies"


# --- PDF ------------------------------------------------------------------


def test_wrap_text_is_lossless_and_fits_the_width():
    """Every paragraph rejoins exactly; every line fits unless one glyph cannot."""
    generator = random.Random(926)
    alphabet = "abc defghij  klmnopqrstuvwxyzÉλ-—.,\t" + "W" * 3
    for _ in range(200):
        text = "".join(
            generator.choice(alphabet) for _ in range(generator.randint(0, 300))
        )
        text += "\n\n" + "x" * generator.randint(0, 400)
        width = generator.uniform(4, 300)
        lines = pdf_design.wrap_text(text, width, 9)
        assert "".join(lines) == "".join(text.expandtabs().split("\n"))
        assert len(lines) >= text.count("\n") + 1
        for line in lines:
            visible = line.rstrip()
            assert (
                len(visible) <= 1 or pdf_design.text_width(visible, 9) <= width + 1e-9
            )


def frames(monkeypatch, render):
    """Render one PDF and return the text drawn on each page."""
    from matplotlib.backends.backend_pdf import PdfPages

    pages, current = [], []
    text = pdf_design.Canvas.text
    savefig = PdfPages.savefig

    def record(canvas, x, y, value, *args, **kwargs):
        """Collect each drawn string for the page being drawn."""
        current.append(value)
        return text(canvas, x, y, value, *args, **kwargs)

    def save(pdf, figure, **kwargs):
        """Close the page's text list when the page is saved."""
        pages.append(list(current))
        current.clear()
        return savefig(pdf, figure, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", record)
    monkeypatch.setattr(PdfPages, "savefig", save)
    output = io.BytesIO()
    count = render(output)
    assert output.getvalue().startswith(b"%PDF")
    assert count == len(pages)
    return pages


def assert_framed(pages, title, notice=None):
    """Every page repeats the title, parish line, notice and "Page N of M"."""
    total = len(pages)
    for number, drawn in enumerate(pages, 1):
        assert title in drawn
        assert any(value.startswith("SAMPLE PARISH") for value in drawn)
        assert f"Page {number:,} of {total:,}" in drawn
        if notice:
            assert notice in drawn


@pytest.mark.parametrize("postal", [False, True])
def test_directory_pdfs_frame_every_page(monkeypatch, postal):
    """Table and address-card pages share the frame; the table heading repeats."""
    report = directory(
        [family(family_duid=index) for index in range(60)], postal=postal
    )
    pages = frames(
        monkeypatch, lambda output: render_directory(report, output, format="pdf")
    )
    assert len(pages) > 1
    assert_framed(
        pages, report.title, "Sensitive: Family codes. Authorized recipients only."
    )
    if not postal:
        assert all("Family code" in drawn for drawn in pages)
    drawn = [value for page in pages for value in page]
    assert sum("ABCDEFGH" in value for value in drawn) == 60
    # The Testing-mode note is on every page, below the privacy line.
    report = directory(
        [family(family_duid=index) for index in range(60)],
        postal=postal,
        testing=True,
    )
    pages = frames(
        monkeypatch, lambda output: render_directory(report, output, format="pdf")
    )
    note = pdf_design.wrap_text(
        TESTING_NOTE, pdf_design.BODY_WIDTH - 90, pdf_design.FOOTER_SIZE
    )[0]
    assert len(pages) > 1 and all(note in drawn for drawn in pages)


def test_record_pdfs_frame_every_page(monkeypatch):
    """Information PDFs draw cards inside the frame."""
    report = information(count=4)
    pages = frames(monkeypatch, lambda output: information_pdf(report, output))
    assert len(pages) > 1
    assert_framed(
        pages,
        report.title,
        "Sensitive parish information. Share only with authorized recipients.",
    )


def test_frame_escapes_glyphs_the_fonts_cannot_draw():
    """A title or detail outside the fonts' coverage becomes a visible escape."""
    frame = pdf_design.PdfFrame(title="Family 中", details=("Note \x1b",))
    assert frame.header_lines == ["Note \\u001b"]
    assert pdf_design.safe(frame.title) == "Family \\u4e2d"
    # Every escaped character is drawable in both body faces.
    assert all(ord(c) in pdf_design.pdf_glyphs() for c in "Family \\u4e2d")


def draw_record_page(canvas, page, *, frame):
    """``pdf_design.draw_record_page`` with the frame bound by keyword."""
    pdf_design.draw_record_page(canvas, page, frame)


class Recorder:
    """A stand-in canvas that records where a page body draws."""

    def __init__(self):
        """Start with nothing drawn."""
        self.extents = []

    def text(self, x, y, text, size, *args, **kwargs):
        """A text line spans about its size above and a quarter below its baseline."""
        if text:
            self.extents.append((y - size, y + size / 4))

    def rect(self, x, y, width, height, *args, **kwargs):
        """A rectangle spans its own height."""
        self.extents.append((y, y + height))

    def hline(self, x0, x1, y, color, width):
        """A rule spans its thickness."""
        self.extents.append((y - width / 2, y + width / 2))


def body_extents(frame, pages, draw):
    """Draw each page body on a recorder and return what it covered."""
    recorder = Recorder()
    for page in pages:
        draw(recorder, page)
    return recorder.extents


def assert_inside(frame, extents):
    """Nothing a body draws reaches the header or the footer."""
    assert extents
    assert min(top for top, _ in extents) >= frame.body_top - 1e-6
    assert max(bottom for _, bottom in extents) <= frame.body_bottom + 1e-6


def test_every_body_stays_between_the_header_and_the_footer():
    """Tables, record cards and address cards never draw past body_bottom."""
    phones = [
        dict(owner=f"Head {number}", kind="cell", value="202-555-0123")
        for number in range(80)
    ]
    rows = [family(family_duid=index) for index in range(30)]
    rows.append(family(family_duid=99, phones=phones))
    report = directory(rows, reach="neither", testing=True)
    frame = directory_frame(report)
    table = directory_table(report)
    pages = list(pdf_design.table_pages(table, table_rows(report), frame))
    assert_inside(
        frame, body_extents(frame, pages, pdf_design.draw_table(table, frame))
    )

    postal = directory(rows, postal=True)
    frame = directory_frame(postal)
    cards = [pdf_design.card_lines(block) for block in address_blocks(postal)]
    pages = list(pdf_design.card_pages(cards, frame))
    assert_inside(
        frame,
        body_extents(frame, pages, lambda c, p: pdf_design.draw_cards(c, p, frame)),
    )

    document = information(count=5)
    frame = pdf_design.PdfFrame.for_document(document)
    pages = list(pdf_design.record_pages(information_records(document), frame))
    assert_inside(
        frame,
        body_extents(frame, pages, partial(draw_record_page, frame=frame)),
    )


@pytest.mark.parametrize("split", [False, True])
def test_a_table_page_filled_exactly_keeps_its_closing_rule_inside(split):
    """The rule under a page's last row stays above body_bottom.

    Half the closing rule hangs below the last row, so a body exactly as tall
    as the heading plus whole rows (or plus one split row's lines, since a
    split row always fills its page) must not take that last row: the rule
    would cross body_bottom by a fraction of a point.
    """
    table = pdf_design.Table(("Family", "Notes"), (pdf_design.BODY_WIDTH / 2,) * 2)
    one_row = pdf_design.LINE_PITCH + 2 * pdf_design.ROW_PAD
    if split:
        # One row of 40 lines, on a body that fits exactly 6 of its lines.
        rows = [("Example", "\n".join(f"line {n}" for n in range(40)))]
        rows_height = 6 * pdf_design.LINE_PITCH + 2 * pdf_design.ROW_PAD
    else:
        # Ten one-line rows, on a body that fits exactly 4 of them.
        rows = [(f"Family {n}", "note") for n in range(10)]
        rows_height = 4 * one_row
    top = 100.0
    bottom = top + table.heading_height + rows_height
    frame = SimpleNamespace(body_top=top, body_bottom=bottom, body_height=bottom - top)
    pages = list(pdf_design.table_pages(table, rows, frame))
    assert len(pages) > 1
    assert_inside(
        frame, body_extents(frame, pages, pdf_design.draw_table(table, frame))
    )


def test_record_cards_move_whole_and_only_a_page_tall_card_splits():
    """A card never splits when it fits a page; a taller one repeats its title."""
    frame = pdf_design.PdfFrame(title="Cards")
    cards = [
        pdf_design.Record(
            title=f"Card {index}",
            fields=tuple((f"Field {line}", "value") for line in range(index % 9 + 1)),
        )
        for index in range(60)
    ]
    tall = pdf_design.Record(title="Tall", fields=(("Text", "line\n" * 120),))
    pages = list(pdf_design.record_pages([*cards, tall], frame))
    pieces = [piece for page in pages for piece in page]
    for card in cards:
        [piece] = [piece for piece in pieces if piece.record is card]
        assert len(piece.lines) == len(pdf_design.record_body(card))
    tall_titles = [piece.titles for piece in pieces if piece.record is tall]
    assert len(tall_titles) > 1
    assert tall_titles[0] == ("Tall",)
    assert all(titles == ("Tall (continued)",) for titles in tall_titles[1:])
    for page in pages:
        used = sum(pdf_design.piece_height(piece) for piece in page)
        used += pdf_design.CARD_SPACING * (len(page) - 1)
        assert used <= frame.body_height + 1e-6


def test_a_page_tall_title_is_cut_and_stays_above_the_footer():
    """A title taller than a page ends in an ellipsis; nothing passes body_bottom.

    Each piece keeps room for a body line, and a "(continued)" piece carries
    only the title's first line.
    """
    frame = pdf_design.PdfFrame(title="Cards", notice="Private.", note="Testing.")
    name = "Squyres " * 600
    tall = pdf_design.Record(title=name, fields=(("Text", "line\n" * 200),))
    pages = list(pdf_design.record_pages([tall], frame))
    pieces = [piece for page in pages for piece in page]
    assert len(pieces) > 1 and all(piece.lines for piece in pieces)
    assert pieces[0].titles[-1].endswith("…")
    assert all(
        len(piece.titles) == 1 and piece.titles[0].endswith("… (continued)")
        for piece in pieces[1:]
    )
    assert_inside(
        frame, body_extents(frame, pages, partial(draw_record_page, frame=frame))
    )


def test_eyebrow_escapes_after_uppercasing_and_wraps():
    """Uppercasing an escape would change it; a long eyebrow pushes the body down."""
    frame = pdf_design.PdfFrame(title="T", eyebrow="Parish \x1b")
    assert frame.eyebrow_lines == ["PARISH \\u001b"]
    short = pdf_design.PdfFrame(title="T", eyebrow="Parish")
    long = pdf_design.PdfFrame(title="T", eyebrow="Parish " * 60)
    assert len(long.eyebrow_lines) > 1
    assert long.body_top == short.body_top + pdf_design.EYEBROW_PITCH * (
        len(long.eyebrow_lines) - 1
    )


def test_filters_read_as_plain_words():
    """Search and sort are always stated; other filters only when they narrow."""
    assert (
        filters_and_sort(
            {
                "sort": "newest",
                "history": "current",
                "search": "",
                "state": "any",
                "start": "",
                "zone": "America/New_York",
            }
        )
        == "History: current · Search: none · Sort: newest"
    )
    # A search is said, never its text, which may name a Family (#4277), and a
    # stored option's id says nothing.
    option = "6f0c0f2e-1111-4222-8333-444455556666"
    assert (
        filters_and_sort(
            {
                "search": "Lee",
                "share": option,
                "first_start": "2026-11-01",
                "zone": "America/New_York",
            }
        )
        == "First start: 2026-11-01 · Search: yes · Share: one chosen"
        " · Zone: America/New_York"
    )


def chart_document(days, *, families=3, pledge="1234.56"):
    """A participation document of ``days`` days with one missing day.

    ``families`` and ``pledge`` set the largest Family count and pledge
    total, so the value axes' tick labels can be made as wide as a large
    parish's; the missing day makes the gap note draw too.
    """
    value = participation()
    first = value.days[0].local_date
    rows = [
        replace(
            value.days[0],
            local_date=first + timedelta(days=index),
            first_responses=1,
            cumulative_responses=max(1, families * (index + 1) // days),
            cohort_denominator=max(families, 1234),
            pledge_total=Decimal(pledge),
        )
        for index in range(days)
    ]
    rows[0] = replace(
        rows[0],
        first_responses=0,
        cumulative_responses=0,
        cohort_denominator=0,
        source_generation=None,
        source_as_of=None,
        population_available=False,
        pledge_available=False,
        pledge_total=None,
    )
    return replace(
        value,
        first_date=first,
        last_date=rows[-1].local_date,
        days=tuple(rows),
        source_as_of=value.source_as_of + timedelta(days=days),
        requested_at=value.requested_at + timedelta(days=days),
    )


def test_participation_pdf_holds_the_dashboard_sections_in_page_order(monkeypatch):
    """The participation PDF is the Response dashboard's sections (#1557).

    Landscape pages in the shared frame (#926): the Summary table, the chart
    page, then the daily table, each page naming its section and numbered
    in the file. The frame states no request or capture time: the chart's
    provenance stays in the file's metadata (#575).
    """
    value = replace(chart_document(3), summary=summary())
    from matplotlib.backends.backend_pdf import PdfPages

    drawn, figures, current = [], [], []

    original, text = PdfPages.savefig, pdf_design.Canvas.text

    def keep(self, figure=None, **options):
        """Keep each page's drawn text, then save it as usual."""
        # The chart's own words are matplotlib's, the frame's the canvas's.
        figures.append([*current, *(text.get_text() for text in figure.texts)])
        current.clear()
        return original(self, figure, **options)

    def record(canvas, x, y, value, *args, **options):
        """Collect each string the canvas draws."""
        current.append(value)
        return text(canvas, x, y, value, *args, **options)

    monkeypatch.setattr(pdf_design.Canvas, "text", record)
    monkeypatch.setattr(PdfPages, "savefig", keep)
    output = io.BytesIO()
    charts.render_participation(value, output, format="pdf")
    data = output.getvalue()
    assert len(re.findall(rb"/Type /Page\b", data)) == 3
    assert b"/MediaBox [ 0 0 792 612 ]" in data
    assert f"/Creator ({charts.PDF_RENDERER_VERSION})".encode() in data
    assert [[line for line in page if line in SECTIONS] for page in figures] == [
        ["Summary"],
        ["Daily participation"],
        ["Daily participation"],
    ]
    for number, page in enumerate(figures, 1):
        assert "Family participation — Including Families that left" in page
        assert "EXAMPLE PARISH · ANNUAL STEWARDSHIP" in page
        assert f"Page {number} of 3" in page
        drawn += page
    assert "Missing observations are gaps, not zero." in figures[1]
    assert "Link followed" in figures[0] and "60%" in figures[0]
    assert charts.RENDERER_VERSION not in " ".join(drawn)
    assert not any(word in text for text in drawn for word in ("Requested", "Captured"))


def test_participation_pdf_without_a_summary_has_the_daily_section_only():
    """A latest-data handoff's PDF (no captured Summary): chart, then table."""
    output = io.BytesIO()
    charts.render_participation(chart_document(3), output, format="pdf")
    assert len(re.findall(rb"/Type /Page\b", output.getvalue())) == 2


SECTIONS = ("Summary", "Daily participation")


@pytest.mark.parametrize(
    ("days", "families", "pledge"),
    [
        (3, 3, "1234.56"),
        (120, 4321, "12345678.90"),
        (365, 4321, "12345678.90"),
    ],
)
def test_participation_chart_pdf_stays_inside_the_frame(days, families, pledge):
    """Everything the chart draws sits inside the frame body and margins.

    Wide value-axis labels ($12,345,678 and 4-digit Family counts) and the
    first rotated date of a long campaign must not cross the page margins.
    The figure is drawn at 72 dpi, the PDF's own, so pixels are points.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    value = chart_document(days, families=families, pledge=pledge)
    frame = charts.pdf_frame(value)
    with charts.participation_figure(value, pdf=True) as figure:
        assert figure.dpi == 72
        renderer = FigureCanvasAgg(figure).get_renderer()
        note = next(t for t in figure.texts if t.get_text().startswith("Missing"))
        for artist in (*figure.axes, *figure.legends, note):
            box = artist.get_tightbbox(renderer)
            top = pdf_design.PAGE_HEIGHT - box.y1
            bottom = pdf_design.PAGE_HEIGHT - box.y0
            assert frame.body_top <= top and bottom <= frame.body_bottom, artist
            assert box.x0 >= pdf_design.MARGIN - 0.01, (artist, box.x0)
            right = pdf_design.PAGE_WIDTH - pdf_design.MARGIN + 0.01
            assert box.x1 <= right, (artist, box.x1)


def test_threads_measure_new_characters_one_at_a_time(monkeypatch):
    """Two PDFs starting together share the font, which only one thread may use: the
    others wait their turn, and every width is right (#3979)."""
    text = "Saint Zoë & Šárka: 0123456789"
    right = pdf_design.text_width(text, 9)
    monkeypatch.setitem(pdf_design._ADVANCES, "regular", {})
    font, using, overlaps = pdf_design._font("regular"), Lock(), []
    start = Barrier(4)

    def load_char(code):
        """Note a second thread instead of letting it into the font, which can end
        the process."""
        if not using.acquire(blocking=False):
            overlaps.append(chr(code))
            using.acquire()
        try:
            sleep(0.001)
            return font.load_char(code)
        finally:
            using.release()

    def measure(_):
        """Measure the same new text as the other threads, at the same time."""
        start.wait(20)
        return pdf_design.text_width(text, 9)

    monkeypatch.setattr(
        pdf_design, "_font", lambda face: SimpleNamespace(load_char=load_char)
    )
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(measure, range(4))) == [right] * 4
    assert overlaps == []
