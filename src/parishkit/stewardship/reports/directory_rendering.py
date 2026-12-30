"""CSV, XLSX and PDF files for the directory exports (directory_documents).

CSV is exactly one header row plus one row per Family, so it opens cleanly
in a spreadsheet or a word processor's mail merge. XLSX has the same sheet
plus the shared "Report information" sheet. PDF puts the report details in
each page's header and footer: a table for the Family-code directory (record
cards when its columns don't fit the page), and one address block per Family
for the postal mail merge.
"""

from parishkit.stewardship.web import dates
from parishkit.stewardship.web.exports import csv_cell, csv_writer

from .directory_documents import (
    ADDRESS_DETAIL,
    COUNTED_DETAIL,
    HEAD_EMAILS_DETAIL,
    UNADDRESSED_DETAIL,
    UNNAMED_DETAIL,
)
from .information_rendering import information_xlsx

# Relative column widths of the Family-code table. Family holds the surname
# and the heads of household; long cells wrap within their column. Phone
# numbers is wide enough that "Name (kind): +1 (555) 555-0123" fits a line.
# A column whose longest value needs more gets it (``Table.fitted``).
# ParishSoft status (#1216) took its room from Family and Family head emails,
# which both wrap, so every table's total weight, and with it every other
# column's width, is what it was before that column.
# The response columns (#933) are only in the file when the page shows them;
# a compact time ("Sep 30, 2026 12:04 PM") wraps onto two lines at its weight.
# Phone numbers grew with Entered by Staff (#4326), to keep its share.
COLUMN_WEIGHTS = {
    "Family": 14,
    "ParishSoft status": 8,
    "Family DUID": 7,
    "Envelope number": 6,
    "Submissions": 8,
    "What to check": 12,
    "Invitation delivered": 10,
    "Link followed": 10,
    "Form opened": 10,
    "Got past the first step": 10,
    "First submitted": 10,
    "Last submitted": 10,
    "Entered by Staff": 7,
    "Family code": 8,
    "Phone numbers": 35,
    "Family head emails": 26,
}
# List cells whose entries ("; "-separated) each start a new line in the PDF.
LIST_COLUMNS = frozenset({"Phone numbers", "Family head emails"})


def directory_csv(document, output):
    """One header row and one row per Family; no metadata row or record column."""
    with csv_writer(output) as writer:
        writer.writerow(document.headings)
        for row in document.rows:
            writer.writerow(tuple(map(csv_cell, row)))


def directory_table(document):
    """The Family-code table's columns, sized for the landscape page."""
    from .pdf_design import Table

    return Table.fitted(
        document.headings,
        list(table_rows(document)),
        [COLUMN_WEIGHTS[name] for name in document.headings],
    )


def pdf_cell(value):
    """One PDF table cell's text: a time in the parish's compact format (as
    the response lists print it), a count grouped as on the page, a missing
    value blank, and any other text unchanged."""
    if value is None:
        return ""
    if isinstance(value, int):
        return f"{value:,}"
    return dates.display_text(value, compact=True)


def table_rows(document):
    """The PDF table's rows: each phone and each head's emails on its own line.

    Only the separating space becomes a line break, so every character of
    the cell is still drawn; CSV and XLSX keep the one-line cell. Response
    times and counts are formatted by ``pdf_cell``.
    """
    lists = [heading in LIST_COLUMNS for heading in document.headings]
    for row in document.rows:
        yield [
            pdf_cell(value).replace("; ", ";\n") if listed else pdf_cell(value)
            for value, listed in zip(row, lists, strict=True)
        ]


def address_blocks(document):
    """One mailing-label style card per Family for the postal PDF.

    Each card is (text, emphasis) pairs: the addressee (or a plain warning
    when there is no usable mailing address), the address, and a muted
    follow-up line naming the Family, its DUID and its Family code.
    """
    names = document.headings
    for row in document.rows:
        values = dict(zip(names, row, strict=True))
        city = ", ".join(filter(None, (values["City"], values["State"])))
        # A blank Addressee means no usable mailing address (see
        # directory_document); say so rather than print a bare Family line.
        addressee = values["Addressee"]
        lines = [
            (addressee, "title")
            if addressee
            else ("No usable mailing address", "warning"),
            *((values[f"Address line {index}"], "") for index in (1, 2, 3)),
            (" ".join(filter(None, (city, values["ZIP"]))), ""),
            (
                f"Family: {values['Family']} · ParishSoft DUID "
                f"{values['ParishSoft DUID']} · Family code "
                f"{values['Family code'] or 'unavailable'}",
                "muted",
            ),
        ]
        yield tuple((text, emphasis) for text, emphasis in lines if text)


def directory_frame(document):
    """The shared page frame with the directory's counts and filters, and, on
    the postal file, which address it holds."""
    from .pdf_design import PdfFrame, escape_note

    details = dict(document.metadata)
    counts = f"{details['Families in this file']} Families in this file"
    if document.postal:
        counts += (
            f" · {details[UNADDRESSED_DETAIL]} with no usable mailing address "
            "(address left blank)"
        )
        if UNNAMED_DETAIL in details:
            counts += f" · {UNNAMED_DETAIL}: {details[UNNAMED_DETAIL]}"
    lines = [f"{counts} · Filters: {details['Filters applied']}"]
    if document.postal:
        lines.append(details[ADDRESS_DETAIL])
    # Head emails read from newer ParishSoft data than the capture, and the
    # moment the Response choice was counted (#933), when the file has them.
    for key in (HEAD_EMAILS_DETAIL, COUNTED_DETAIL):
        if key in details:
            lines.append(f"{key} {dates.display_text(details[key])}")
    # An address card leaves out some of its row's columns.
    printed = (
        [[text for text, _ in block] for block in address_blocks(document)]
        if document.postal
        else document.rows
    )
    lines.extend(escape_note(details.values(), *printed))
    return PdfFrame.for_document(document, details=lines, stamp_key="Captured at")


def directory_pdf(document, output):
    """A zebra table (Family codes) or address cards (postal), framed.

    A Family-code file whose columns can't all hold their longest value (such
    as one with response dates and long emails, #4042) prints one record card
    for each Family instead.
    """
    from . import pdf_design

    frame = directory_frame(document)
    if document.postal:
        cards = [pdf_design.card_lines(block) for block in address_blocks(document)]
        pages = list(pdf_design.card_pages(cards, frame))

        def draw(canvas, page):
            """One page of address cards."""
            pdf_design.draw_cards(canvas, page, frame)

    else:
        table = directory_table(document)
        if not table.whole:
            return pdf_design.write_records(
                output,
                frame,
                lambda: pdf_design.row_records(document.headings, table_rows(document)),
                requested_at=document.requested_at,
            )
        pages = list(pdf_design.table_pages(table, table_rows(document), frame))
        draw = pdf_design.draw_table(table, frame)
    return frame.write(
        output, pages, len(pages), draw, requested_at=document.requested_at
    )


def render_directory(document, output, *, format):
    """Only the three compiled directory formats are executable."""
    renderers = {"csv": directory_csv, "xlsx": information_xlsx, "pdf": directory_pdf}
    try:
        renderer = renderers[format]
    except (KeyError, TypeError) as error:
        raise ValueError("Unsupported directory export format.") from error
    return renderer(document, output)
