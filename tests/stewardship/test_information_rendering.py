"""Complete, safe information exports without database or provider startup."""

import csv
import io
import warnings
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import accumulate

import pytest
from openpyxl import load_workbook
from openpyxl.styles.numbers import BUILTIN_FORMATS

from parishkit.stewardship.reports.file_filters import NARROWED
from parishkit.stewardship.reports.information_documents import (
    HEADINGS,
    information_document,
)
from parishkit.stewardship.reports.information_rendering import (
    information_csv,
    information_pdf,
    information_records,
    information_xlsx,
    plain,
    visible_text,
)
from parishkit.stewardship.reports.information_worklist import WorklistQuery
from parishkit.stewardship.reports.pdf_design import (
    BODY_SIZE,
    HIDDEN_FIELDS,
    VALUE_WIDTH,
    pdf_glyphs,
    record_body,
    safe,
    text_width,
)
from parishkit.stewardship.source.snapshot_names import FAMILY_NAMES_FULL


def card_text(records):
    """Each card as drawn: its title and tag, then (label, text) per line.

    Count tiles give their label and figure; a line holding two short
    fields gives both.
    """
    for record in records:
        yield "Title", record.title
        if record.tag:
            yield "Tag", record.tag
        for line in record_body(record):
            if line.kind == "stats":
                yield from ((label, safe(plain(value))) for label, value in line.text)
                continue
            yield line.label, line.text
            if line.right:
                yield line.right


def document_metadata():
    """The captured campaign and source details every sample report shares."""
    instant = "2026-10-02T12:00:00+00:00"
    return dict(
        id="campaign",
        name="Sample campaign",
        source_id="source",
        source_generation=1234,
        source_as_of=instant,
        family_names=FAMILY_NAMES_FULL,
        observed_at=instant,
        timezone="America/Detroit",
    )


def document(*, count=1, history=True, **changes):
    """Use hostile literal values and enough text to cross a PDF page boundary.

    ``changes`` replace the item's values.
    """
    instant = "2026-10-02T12:00:00+00:00"
    item = (
        dict(
            id="item",
            version=3,
            family_name="=Sample <Family>",
            family_duid=12345,
            submitted_at=instant,
            disposition="current_actionable",
            replacement_id=None,
            text="First line\n\n" + "x" * 4200 + "\nFINAL TEXT MARKER",
            follow_up_needed=True,
            followed_up_at=instant,
            completed_by="staff@example.org",
            review_decision="accepted",
            decided_at=instant,
            decided_by="staff@example.org",
            notes="+Literal notes",
            previously_reported=True,
            correction_resolved=False,
            history=[
                dict(
                    version=2,
                    follow_up_needed=True,
                    followed_up_at=None,
                    notes="@Older notes",
                    created_at=instant,
                    actor_label="staff@example.org",
                    review_decision="accepted",
                    confirm_clear=False,
                    followed_up=False,
                )
            ],
        )
        | changes
    )
    return information_document(
        dict(
            metadata=document_metadata(),
            total=count,
            rows=[item] * count,
        ),
        dict(filters={"search": "private"}, history=history),
        parish_name="Sample Parish",
        requested_at=datetime(2026, 10, 2, 13, tzinfo=UTC),
        timezone="America/Detroit",
    )


def _information_details(filters):
    """The report information of a sample capture with these filters."""
    report = information_document(
        dict(metadata=document_metadata(), total=0, rows=[]),
        dict(filters=filters, history=False),
        parish_name="Sample Parish",
        requested_at=datetime(2026, 10, 2, 13, tzinfo=UTC),
        timezone="America/Detroit",
    )
    return dict(report.metadata)


def test_an_undated_capture_names_no_date_range():
    """The page has no submitted-date filter (#1888): its capture's empty
    days and zone, and the date-filter zone, are left out of the file."""
    details = _information_details(
        {"search": "", "start": "", "end": "", "zone": "UTC", "sort": "name"}
    )
    assert "Campaign date-filter time zone" not in details
    assert "Submitted from" not in details and "Submitted through" not in details


@pytest.mark.parametrize(
    "stage,words",
    [
        ("to_review", "Stage: To review or Ignored."),
        ("ignored", "Stage: To review or Ignored."),
        ("to_handle", "Stage: To handle."),
        ("handled", "Stage: Handled."),
        ("history", "Stage: Every stage and History."),
        ("all", "Stage: Every stage."),
    ],
)
def test_the_file_says_its_part_of_the_list_in_words(stage, words):
    """As the other lists' files do (#4277, #4447): the Stage by name, and that a
    search shortens the list, never the text, which may name a Family."""
    query = WorklistQuery.parse({"stage": stage, "search": "Smith"})
    filters = query.export_values("family")
    said = _information_details(filters)["Filters"]
    assert said == f"{words} {NARROWED}"
    assert _information_details(filters | {"search": ""})["Filters"] == words


def test_a_dated_capture_keeps_its_date_range():
    """A ``pk-admin export information --start`` capture keeps both."""
    details = _information_details(
        {"search": "", "start": "2026-11-01", "end": "", "zone": "UTC"}
    )
    assert details["Campaign date-filter time zone"] == "America/Detroit"
    assert details["Submitted from"] == "2026-11-01 (UTC)"
    assert "Submitted through" not in details
    assert details["Filters"] == NARROWED


@pytest.mark.parametrize("history", [True, False])
def test_csv_full_results_and_formula_safety(history):
    """More than a UI page, complete text/history, immutable local-time metadata."""
    report = document(count=51, history=history)
    stream = io.BytesIO()
    information_csv(report, stream)
    assert not stream.closed and b"\r\n" in stream.getvalue()
    reader = csv.DictReader(io.StringIO(stream.getvalue().decode("utf-8-sig")))
    rows = list(reader)
    # Exactly the table (#966): the headings, then one row per record, with
    # no report-information columns or row.
    assert tuple(reader.fieldnames) == HEADINGS
    assert len(rows) == 51 * (2 if history else 1)
    items = [row for row in rows if not row["Changed at"]]
    assert len(items) == 51
    assert all(row["Family"] == "'=Sample <Family>" for row in items)
    assert all(row["Staff notes"] == "'+Literal notes" for row in items)
    assert items[-1]["Submitted text"].endswith("FINAL TEXT MARKER")
    # CSV timestamps are ISO 8601 in the stated display time zone (#221).
    assert items[-1]["Submitted"] == "2026-10-02 08:00:00-04:00"
    # No internal references (PR #929, #966): an earlier workflow row
    # follows its item and repeats the item's identity, so a reader can
    # match them; it alone has a Changed at time.
    assert not {"Row type", "Version", "Item reference"} & set(reader.fieldnames)
    assert all("item" not in row.values() for row in rows)
    if history:
        identity = ("Family", "Family DUID", "Submitted", "Submitted text")
        for item, revision in zip(rows[0::2], rows[1::2], strict=True):
            assert not item["Changed at"] and revision["Changed at"]
            assert all(revision[key] == item[key] for key in identity)
            assert revision["Staff notes"] == "'@Older notes"
    assert len(report.rows[0]) == len(HEADINGS)


def test_replacement_is_named_by_its_submission_time():
    """A superseded item names its replacement's row, or says it is not exported."""
    base = document(count=0)
    payload_item = dict(
        version=1,
        family_name="Smith",
        family_duid=7,
        disposition="current_actionable",
        replacement_id=None,
        text="Request",
        follow_up_needed=False,
        followed_up_at=None,
        completed_by="",
        notes="",
        previously_reported=False,
        correction_resolved=False,
        history=[],
    )
    rows = [
        payload_item
        | dict(
            id="old",
            submitted_at="2026-10-01T12:00:00+00:00",
            disposition="superseded",
            replacement_id="new",
        ),
        payload_item | dict(id="new", submitted_at="2026-10-03T12:00:00+00:00"),
        payload_item
        | dict(
            id="older",
            submitted_at="2026-09-30T12:00:00+00:00",
            disposition="superseded",
            replacement_id="filtered-out",
        ),
    ]
    report = information_document(
        dict(metadata=document_metadata(), total=3, rows=rows),
        dict(filters={"sort": "oldest"}, history=False),
        parish_name="Sample Parish",
        requested_at=base.requested_at,
        timezone="America/Detroit",
    )
    stream = io.BytesIO()
    information_csv(report, stream)
    older, old, new = list(
        csv.DictReader(io.StringIO(stream.getvalue().decode("utf-8-sig")))
    )
    assert old["Disposition"] == "Superseded by a later response"
    assert old["Replaced by request submitted"] == new["Submitted"]
    assert new["Replaced by request submitted"] == ""
    assert older["Replaced by request submitted"] == "Not in this export"
    # The PDF card says the same in the parish date format.
    _, _, card, *_ = information_records(report)
    assert dict(card.fields)["Replaced by request submitted"] == datetime(
        2026, 10, 3, 12, tzinfo=UTC
    )


def test_xlsx_values_are_literal_complete_and_structured():
    """Test ParishKit's cell construction, not the spreadsheet library itself."""
    stream = io.BytesIO()
    information_xlsx(document(), stream)
    book = load_workbook(io.BytesIO(stream.getvalue()))
    try:
        sheet = book["Information"]
        # The same headings as the CSV, with no internal references.
        assert [cell.value for cell in sheet[1]] == list(HEADINGS)
        # The weekly digest's columns left with it (#2102); the Timeline
        # and the request's history keep the record.
        assert HEADINGS[-2:] == ("Changed at", "Changed by")
        for retired in ("Previously reported", "Correction resolved"):
            assert retired not in HEADINGS
        details = [row[0].value for row in book["Report information"].iter_rows()]
        assert "Digest resolution" not in details
        assert "item" not in [cell.value for cell in sheet[2]]
        # The earlier workflow row (the one with a Changed at time) repeats
        # its item's identity.
        # ParishSoft status (#1216) is column B, Stage (#4321) column H.
        assert sheet["B2"].value is None
        assert sheet["R2"].value is None and sheet["R3"].value is not None
        assert all(sheet[f"{c}3"].value == sheet[f"{c}2"].value for c in "ABCDEGHIJ")
        assert sheet["A2"].value == "=Sample <Family>" and sheet["A2"].data_type == "s"
        assert sheet["J2"].value.endswith("FINAL TEXT MARKER")
        assert sheet["P3"].value == "@Older notes" and sheet["P3"].data_type == "s"
        # Stage is the item's own; who decided and when are the item row's alone,
        # and which decision it was the earlier row's.
        assert sheet["H2"].value == "Handled"
        assert (sheet["Q2"].value, sheet["Q3"].value) == (None, "Accepted")
        assert sheet["N2"].value == "staff@example.org" and sheet["O2"].is_date
        assert sheet["N3"].value is None and sheet["O3"].value is None
        # A Family-keyed sheet keeps its Family column in view too.
        assert sheet.freeze_panes == "B2" and sheet.print_title_rows == "$1:$1"
        assert sheet.auto_filter.ref == "A1:S3"
        # Native date-time cells in Excel's locale-aware built-in format 22.
        requested = book["Report information"]["B7"]
        assert requested.value == datetime(2026, 10, 2, 9, 0)
        assert requested.is_date and requested.number_format == BUILTIN_FORMATS[22]
    finally:
        book.close()


def test_pdf_pagination_preserves_all_long_text_and_history():
    """The exact line plan drawn by PDF preserves paragraphs, tails and long words."""
    report = document()
    lines = tuple(text for _, text in card_text(information_records(report)))
    assert any("FINAL TEXT MARKER" in line for line in lines)
    assert (
        sum(len(line.strip()) for line in lines if set(line.strip()) == {"x"}) == 4200
    )
    assert any("@Older notes" in line for line in lines)
    # PDFs use the parish date format (the default US long style here).
    assert any("October 2, 2026 at 9:00 AM EDT" in line for line in lines)
    # Every line fits the value column by the font's own glyph widths.
    assert all(text_width(line, BODY_SIZE) <= VALUE_WIDTH for line in lines)
    stream = io.BytesIO()
    pages = information_pdf(report, stream)
    assert pages > 1 and stream.getvalue().startswith(b"%PDF")
    assert not stream.closed


def test_empty_reports_still_include_source_and_request_provenance():
    """No-result exports remain self-identifying without inventing an item row.

    The CSV is just the headings; the XLSX's report information still
    names the source and request times, with no internal references.
    """
    report = document(count=0)
    stream = io.BytesIO()
    information_csv(report, stream)
    assert stream.getvalue().decode("utf-8-sig") == ",".join(HEADINGS) + "\r\n"
    stream = io.BytesIO()
    information_xlsx(report, stream)
    book = load_workbook(io.BytesIO(stream.getvalue()))
    try:
        details = dict(book["Report information"].iter_rows(values_only=True))
    finally:
        book.close()
    assert details["Matching items"] == "0"
    assert details["Source as of"] == details["Requested at"] - timedelta(hours=1)
    assert not {"Source reference", "Campaign reference"} & set(details)
    assert report.item_count == 0 and not report.rows


def filed(rows, sort, *, history=False, timezone="UTC", ends_at=None):
    """The document made of these captured requests."""
    return information_document(
        dict(metadata=document_metadata(), total=len(rows), rows=rows),
        dict(filters={"sort": sort}, history=history),
        parish_name="Sample Parish",
        requested_at=datetime(2026, 10, 2, 13, tzinfo=UTC),
        timezone=timezone,
        ends_at=ends_at,
    )


def decisions(rows, sort="name"):
    """Each request's DUID, Stage, Last decision and its time in one file, in order."""
    report = filed(rows, sort)
    wanted = [
        HEADINGS.index(name)
        for name in ("Family DUID", "Stage", "Last decision", "Last decision at")
    ]
    return [tuple(row[index] for index in wanted) for row in report.rows]


def request(duid=7, name="Smith, Ann", **changes):
    """One captured request that nobody has decided."""
    return (
        dict(
            id=f"request-{duid}",
            version=1,
            family_name=name,
            family_duid=duid,
            submitted_at="2026-10-01T12:00:00+00:00",
            disposition="current_actionable",
            replacement_id=None,
            text="Request",
            follow_up_needed=False,
            followed_up_at=None,
            completed_by="",
            review_decision=None,
            decided_at=None,
            decided_by=None,
            notes="",
            history=[],
        )
        | changes
    )


WHEN = "2026-10-02T12:00:00+00:00"
DECIDED = dict(decided_at=WHEN, decided_by="staff@example.org")


@pytest.mark.parametrize(
    ("changes", "stage"),
    [
        ({}, "To review"),
        (DECIDED | {"review_decision": "none"}, "To review"),
        (DECIDED | {"review_decision": "ignored"}, "Ignored"),
        # A revision from before migration 0126 says no decision.
        (DECIDED | {"review_decision": None}, "Ignored"),
        (
            DECIDED | {"review_decision": "accepted", "follow_up_needed": True},
            "To handle",
        ),
        (
            DECIDED
            | {
                "review_decision": "accepted",
                "follow_up_needed": True,
                "followed_up_at": WHEN,
            },
            "Handled",
        ),
        (
            DECIDED | {"review_decision": "ignored", "disposition": "withdrawn"},
            "History",
        ),
    ],
)
def test_each_request_says_its_stage_and_last_decision(changes, stage):
    """An ignored request can't be taken for one that nobody has read (#4321)."""
    by, at = (
        ("staff@example.org", datetime(2026, 10, 2, 12, tzinfo=UTC))
        if changes
        else ("", "")
    )
    assert decisions([request(**changes)]) == [("7", stage, by, at)]


@pytest.mark.parametrize(
    ("changes", "stage"),
    [
        ({}, "To review or Ignored"),
        ({"follow_up_needed": True}, "To handle"),
        ({"followed_up_at": WHEN}, "Handled"),
        ({"disposition": "superseded"}, "History"),
    ],
)
def test_an_earlier_capture_says_what_it_cannot_tell(changes, stage):
    """One made before migration 0300 still makes a file, which claims no stage that
    the capture can't tell."""
    row = request(**changes)
    for key in ("review_decision", "decided_at", "decided_by"):
        del row[key]
    assert decisions([row]) == [("7", stage, "", "")]


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        ("name", [3, 2, 1, 5, 4]),
        ("name_desc", [5, 1, 2, 3, 4]),
        ("duid", [1, 2, 3, 4, 5]),
        ("duid_desc", [5, 4, 3, 2, 1]),
        ("oldest", [5, 3, 2, 1, 4]),
        ("newest", [3, 2, 1, 4, 5]),
    ],
)
def test_the_file_is_in_the_pages_order_whatever_the_captures(sort, order):
    """As the page sorts the names it shows: no accents, a space before a comma, a
    missing name last; equal rows by name (#4321). SQL's order is another."""
    names = {1: "Smith, Ann", 2: "Smith Jones, Bo", 3: "Éclair, Cy", 4: None, 5: "Zed"}
    rows = [request(duid, name) for duid, name in names.items()]
    rows[4]["submitted_at"] = "2026-09-01T12:00:00+00:00"
    assert [int(row[0]) for row in decisions(rows, sort)] == order
    assert [int(row[0]) for row in decisions(rows[::-1], sort)] == order


@pytest.mark.parametrize("sort", ["oldest", "newest"])
def test_requests_of_the_hour_that_repeats_keep_their_order(sort):
    """1:50 AM EDT comes before 1:10 AM EST: the file's clock doesn't decide."""
    times = ["2026-11-01T05:50:00+00:00", "2026-11-01T06:10:00+00:00"]
    rows = [request(duid, submitted_at=time) for duid, time in enumerate(times, 1)]
    order = ["01:50:00-04:00", "01:10:00-05:00"]
    for captured in (rows, rows[::-1]):
        report = filed(captured, sort, timezone="America/Detroit")
        shown = [str(row[HEADINGS.index("Submitted")]) for row in report.rows]
        assert [time.split()[1] for time in shown] == (
            order if sort == "oldest" else order[::-1]
        )


def entry(when, decision, **changes):
    """One captured history entry."""
    return (
        dict(
            created_at=f"2026-10-0{when}T12:00:00+00:00",
            actor_label="staff@example.org",
            follow_up_needed=decision == "accepted",
            followed_up=False,
            followed_up_at=None,
            completed_by="Former portal user",
            notes="",
            review_decision=decision,
            confirm_clear=False,
        )
        | changes
    )


def test_a_late_requests_stage_says_so():
    """A request submitted at or after the campaign's end (#4329), on each of its
    rows; one before it, or a file that knows no end, reads as before."""
    ends_at = datetime(2026, 10, 1, 12, tzinfo=UTC)
    early = request(1, "A", submitted_at="2026-10-01T11:59:59+00:00")
    late = request(2, "B", history=[entry(2, None)])
    stage = HEADINGS.index("Stage")
    report = filed([early, late], "name", history=True, ends_at=ends_at)
    said = "To review. Late: after the campaign closed."
    assert [row[stage] for row in report.rows] == ["To review", said, said]
    assert report.rows[1][HEADINGS.index("Submitted")] == ends_at
    without = filed([early, late], "name", history=True)
    assert [row[stage] for row in without.rows] == ["To review"] * 3


def test_each_earlier_row_follows_its_request_and_says_the_decision():
    """In the words of the request's page, which call Handled's undo Back to review;
    two Families of one name stay apart (#4321)."""
    old = entry(1, None)
    captured_before = entry(2, None)
    for key in ("review_decision", "confirm_clear"):
        del captured_before[key]
    rows = [
        request(8, history=[old, captured_before]),
        request(
            7,
            history=[
                entry(1, "ignored"),
                entry(2, "none"),
                entry(3, "accepted"),
                entry(4, "accepted", followed_up=True, followed_up_at=WHEN),
                entry(5, "accepted", confirm_clear=True),
            ],
        ),
    ]
    report = filed(rows, "name", history=True)
    duid, changed = HEADINGS.index("Family DUID"), HEADINGS.index("Changed to")
    assert [(row[duid], row[changed]) for row in report.rows] == [
        ("7", ""),
        ("7", "Ignored"),
        ("7", "Back to review"),
        ("7", "Accepted"),
        ("7", "Handled"),
        ("7", "Back to review"),
        ("8", ""),
        ("8", ""),
        ("8", ""),
    ]


@pytest.mark.parametrize(
    ("changes", "cells"),
    [
        ({}, ("=Sample <Family>", "")),
        ({"active": True}, ("=Sample <Family>", "")),
        ({"active": False}, ("=Sample <Family>", "No longer in this campaign")),
        ({"family_name": None, "active": None}, ("", "Not in ParishSoft")),
    ],
)
def test_parishsoft_status_follows_the_family(changes, cells):
    """The page's badge is a column of its own, on every row of an item (#1216).

    A capture made before the selection returned ``active`` reads as active.
    """
    report = document(**changes)
    assert HEADINGS[:3] == ("Family", "ParishSoft status", "Family DUID")
    assert {row[:2] for row in report.rows} == {cells}


def test_the_familys_phones_and_emails_follow_its_duid():
    """The caller finds both in the file (#4386): on every row of a request, but on
    its PDF card only once, before what the Family wrote."""
    phones = "Alex Example (Mobile): +1 (555) 555-0100"
    emails = "Family record: home@example.org\nAlex Example: alex@example.org"
    report = document(phones=phones, emails=emails)
    assert HEADINGS[2:5] == ("Family DUID", "Phones", "Emails")
    assert [row[3:5] for row in report.rows] == [(phones, emails)] * 2
    _, card = information_records(report)
    assert [label for label, value in card.fields if value][:2] == ["Phones", "Emails"]
    [(_, revision)] = card.children
    assert not {"Phones", "Emails"} & {label for label, _ in revision}
    # A Family that ParishSoft no longer has: blank cells, and no line on the card.
    drawn = {label for label, _ in card_text(information_records(document()))}
    assert not {"Phones", "Emails"} & drawn


def test_a_file_says_when_its_contact_details_are_newer_than_its_rows():
    """Only one whose capture's own data was compacted before it was made."""
    payload = dict(metadata=document_metadata(), total=0, rows=[])
    context = dict(
        parish_name="Sample Parish",
        requested_at=datetime(2026, 10, 9, 13, tzinfo=UTC),
        timezone="America/Detroit",
    )
    choices = dict(filters={}, history=False)
    heading = "Phones and emails as of"
    assert heading not in dict(
        information_document(payload, choices, **context).metadata
    )
    read = datetime(2026, 10, 8, 12, tzinfo=UTC)
    newer = information_document(payload, choices, contacts_as_of=read, **context)
    assert dict(newer.metadata)[heading] == read


def test_format_exclusions_have_lossless_visible_notation():
    """XML controls and unavailable glyphs cannot poison an immutable export."""
    value = "Éλληνικά 中文 🙂\x0b\x1b\ufffe literal \\u000b"
    report = document()
    row = list(report.rows[0])
    row[HEADINGS.index("Submitted text")] = value
    report = replace(report, rows=(tuple(row),))
    expected = "Éλληνικά 中文 🙂\\u000b\\u001b\\ufffe literal \\\\u000b"
    assert visible_text(value) == expected
    stream = io.BytesIO()
    information_xlsx(report, stream)
    book = load_workbook(io.BytesIO(stream.getvalue()))
    try:
        assert book["Information"]["J2"].value == expected
        notes = [str(cell.value) for cell in book["Report information"]["B"]]
        assert any("Unsupported characters" in note for note in notes)
    finally:
        book.close()
    lines = "\n".join(text for _, text in card_text(information_records(report)))
    assert "Éλληνικά" in lines
    # Only a report that needs escapes explains them.
    assert "Unsupported characters" in lines
    assert "\\u4e2d\\u6587" in lines and "\\U0001f642" in lines
    assert "\\u000b\\u001b\\ufffe" in lines and "\\\\u000b" in lines
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        information_pdf(report, io.BytesIO())
    assert not any("Glyph" in str(w.message) for w in caught)


def test_pdf_draws_pages_without_accumulating_wrapped_report(monkeypatch):
    """After the counting pass, drawing reads at most one card past each page."""
    from matplotlib.backends.backend_pdf import PdfPages

    from parishkit.stewardship.reports import information_rendering, pdf_design

    passes, consumed, saved = 0, 0, 0
    savefig = PdfPages.savefig
    frame = pdf_design.PdfFrame.for_document(document())
    total = 60

    def cards():
        """Short cards, so several share each page."""
        return (
            pdf_design.Record(title=f"Card {index}", fields=(("Line", str(index)),))
            for index in range(total)
        )

    ends = list(
        accumulate(len(page) for page in pdf_design.record_pages(cards(), frame))
    )

    def records(document):
        """Expose card consumption without relying on platform memory accounting."""
        nonlocal passes, consumed
        passes += 1
        for card in cards():
            if passes == 2:
                consumed += 1
            yield card

    def save_page(pdf, figure):
        """A whole-report list would consume every card before the first save."""
        nonlocal saved
        assert consumed <= min(ends[saved] + 1, total)
        saved += 1
        return savefig(pdf, figure)

    monkeypatch.setattr(information_rendering, "information_records", records)
    monkeypatch.setattr(PdfPages, "savefig", save_page)
    assert information_pdf(document(), io.BytesIO()) == saved == len(ends) > 2
    assert passes == 2


def test_pdf_cards_are_titled_nested_and_leave_out_internal_fields():
    """The PDF reads as cards holding the CSV's and XLSX's columns."""
    report = document()
    report_card, item = information_records(report)
    assert report_card.title == "About this report"
    assert dict(report_card.stats) == {"Matching items": "1"}
    details = dict(report_card.fields)
    # The page frame states the parish, campaign, filters, capture time and
    # privacy.
    assert report.frame_details == (NARROWED,)
    assert not {"Parish", "Campaign", "Filters", "Captured at", "Privacy"} & set(
        details
    )
    assert "private" not in str(report.metadata)
    assert not HIDDEN_FIELDS & set(details)
    assert "Text representation" not in details
    assert item.title == "=Sample <Family> (DUID 12345)"
    assert item.tag == "Current actionable request"
    labels = {label for label, _ in item.fields}
    assert not HIDDEN_FIELDS & labels
    # Blank fields are not drawn; the workflow revision nests under its item.
    drawn = {label for label, _ in card_text([item])}
    assert "Changed at" not in drawn and "Completed by" in drawn
    [(heading, history)] = item.children
    assert heading.startswith("Earlier workflow · changed October 2, 2026")
    assert heading.endswith("by staff@example.org")
    assert {label: value for label, value in history if value} == {
        "Follow-up needed": "Yes",
        "Staff notes": "@Older notes",
        "Changed to": "Accepted",
    }
    # An ignored request's card says so above its text, beside its disposition.
    _, ignored = information_records(
        document(review_decision="ignored", followed_up_at=None, follow_up_needed=False)
    )
    assert ignored.tag == "Current actionable request"
    assert [label for label, value in ignored.fields if value][:3] == [
        "Submitted",
        "Stage",
        "Submitted text",
    ]
    assert dict(ignored.fields)["Stage"] == "Ignored"
    # Without history the item has no nested blocks.
    _, item = information_records(document(history=False))
    assert not item.children


def test_pdf_escapes_mapped_invisible_format_characters():
    """A cmap entry is not proof that a Unicode format/control glyph is visible."""
    supported = pdf_glyphs()
    assert 0xFEFF in supported
    assert (
        visible_text("before\ufeffafter", supported=supported) == "before\\ufeffafter"
    )
    assert (
        visible_text("a\u200db\x7fc\nd", supported=supported) == "a\\u200db\\u007fc\nd"
    )
