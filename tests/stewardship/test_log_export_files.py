"""System logs' downloaded files: columns, cells and report information.

The download's own pieces (``audit.log_reads``), proven through the page
itself (``pk-admin post logs --form table-export … --out``) in
database/test_admin_generic_reviews_postgresql.py. Moved from
test_admin_reports.py when #2780 retired the System logs commands.
"""

import io
import json
from datetime import UTC, datetime
from uuid import UUID

import pytest


def test_log_csv_and_xlsx_carry_the_same_columns_and_cells():
    """System logs' CSV and XLSX have one column set and the same cells (#966).

    JSON Lines keeps the same records with the details as an object, and a
    PDF is refused: the recorded exception to the three-format rule.
    """
    import csv
    from zoneinfo import ZoneInfo

    from openpyxl import load_workbook

    from parishkit.stewardship.audit import log_reads

    rows = [
        {
            "created_at": datetime(2054, 10, 5, 14, 30, tzinfo=UTC),
            "source": "audit",
            "level": None,
            "event": "system_logs_exported",
            # A formula-like actor: CSV guards it, XLSX keeps it as text.
            "actor": "=1+2",
            "actor_id": UUID("00000000-0000-4000-8000-000000000001"),
            "correlation_id": UUID("00000000-0000-4000-8000-000000000002"),
            "campaign_id": None,
            "subject_id": None,
            "details": {"count": "2", "outcome": "=succeeded"},
        }
    ]
    zone = ZoneInfo("America/New_York")
    as_of = datetime(2054, 10, 5, 15, tzinfo=UTC)
    table = list(
        csv.reader(
            io.StringIO(
                log_reads.export_body(rows, "csv", zone, as_of=as_of).decode(
                    "utf-8-sig"
                )
            )
        )
    )
    book = load_workbook(
        io.BytesIO(log_reads.export_body(rows, "xlsx", zone, as_of=as_of))
    )
    sheet = [
        ["" if value is None else value for value in values]
        for values in book.active.iter_rows(values_only=True)
    ]
    # Plain headings, not program keys (#966); JSON Lines keeps its keys.
    assert table[0] == sheet[0] == list(log_reads.EXPORT_HEADINGS.values())
    assert table[0] == [
        "Time",
        "Source",
        "Level",
        "Type",
        "Actor",
        "Actor identifier",
        "Correlation identifier",
        "Campaign identifier",
        "Subject identifier",
        "Recorded detail",
    ]
    # The cells match, except that CSV guards a formula-like cell with an
    # apostrophe where XLSX stores it as literal text.
    assert sheet[1] == [cell.removeprefix("'") for cell in table[1]]
    assert sheet[1][-1] == "count=2; outcome==succeeded"
    actor = list(log_reads.EXPORT_COLUMNS).index("actor_email")
    assert table[1][actor] == "'=1+2" and sheet[1][actor] == "=1+2"
    assert book.active.cell(2, actor + 1).data_type == "s"
    assert sheet[1][5] == "00000000-0000-4000-8000-000000000001"
    body = log_reads.export_body(rows, "jsonl", zone, as_of=as_of)
    [record] = map(json.loads, body.splitlines())
    assert list(record) == list(log_reads.EXPORT_COLUMNS)
    assert set(log_reads.EXPORT_FORMATS) == {"csv", "xlsx", "jsonl"}
    with pytest.raises(ValueError):
        log_reads.export_choice("pdf", "UTC")


def test_the_files_name_an_actor_that_is_no_portal_user():
    """The CSV and XLSX say what the page's Actor column says (#4322); a program
    reading JSON Lines gets an address or nothing, and the identifier."""
    import csv
    from zoneinfo import ZoneInfo

    from openpyxl import load_workbook

    from parishkit.stewardship.audit import log_reads

    worker, other = UUID(int=1), UUID(int=2)
    family = "A Family (using their code or link)"
    expected = [
        (worker, None, "Background worker"),
        (None, family, family),
        (other, None, "Service, or a former portal user"),
        (None, None, "System"),
    ]
    rows = []
    for identity, kind, _words in expected:
        row = {
            "created_at": datetime(2054, 10, 5, 14, 30, tzinfo=UTC),
            "source": "audit",
            "level": None,
            "event": "system_logs_exported",
            "actor": None,
            "actor_id": identity,
            "actor_kind_label": kind,
            "correlation_id": None,
            "campaign_id": None,
            "subject_id": None,
            "details": {},
        }
        rows.append(row | {"actor_words": log_reads.actor_words(row, {worker})})
    words = [entry[2] for entry in expected]
    zone, as_of = ZoneInfo("UTC"), datetime(2054, 10, 5, 15, tzinfo=UTC)
    text = log_reads.export_body(rows, "csv", zone, as_of=as_of).decode("utf-8-sig")
    assert [line["Actor"] for line in csv.DictReader(io.StringIO(text))] == words
    book = load_workbook(
        io.BytesIO(log_reads.export_body(rows, "xlsx", zone, as_of=as_of))
    )
    at = list(log_reads.EXPORT_COLUMNS).index("actor_email")
    assert [line[at].value for line in book.active.iter_rows(min_row=2)] == words
    body = log_reads.export_body(rows, "jsonl", zone, as_of=as_of)
    records = [json.loads(line) for line in body.splitlines()]
    assert [record["actor_email"] for record in records] == [""] * 4
    assert records[0]["actor_id"] == str(worker)


def test_log_xlsx_report_information_names_the_download():
    """The System logs workbook's "Report information" sheet (#926).

    It states the download time in the chosen zone (a native date-time),
    the zone, the entry count, the export limit and the privacy line, with
    no filters and no Parish or Campaign; the workbook's created time is
    the download time. CSV and JSON Lines stay the entries alone.
    """
    from zoneinfo import ZoneInfo

    from openpyxl import load_workbook

    from parishkit.stewardship.audit import log_reads

    row = {
        "created_at": datetime(2054, 10, 5, 14, 30, tzinfo=UTC),
        "source": "audit",
        "level": None,
        "event": "system_logs_exported",
        "actor": "admin@example.org",
        "actor_id": None,
        "correlation_id": None,
        "campaign_id": None,
        "subject_id": None,
        "details": {},
    }
    zone = ZoneInfo("America/Chicago")
    as_of = datetime(2054, 10, 5, 15, tzinfo=UTC)
    book = load_workbook(
        io.BytesIO(log_reads.export_body([row, row], "xlsx", zone, as_of=as_of))
    )
    assert book.sheetnames == ["System logs", "Report information"]
    sheet = book["Report information"]
    assert list(sheet.iter_rows(values_only=True)) == [
        ("Report", "System logs"),
        # 15:00 UTC is 10:00 AM in Chicago, stored as a native date-time.
        ("Downloaded at", datetime(2054, 10, 5, 10)),
        ("Display time zone", "America/Chicago"),
        ("Entries in this file", "2"),
        ("Entry limit", "The newest 10,000 matching entries"),
        ("Privacy", log_reads.EXPORT_PRIVACY),
    ]
    assert sheet["B2"].is_date
    assert sheet["A1"].font.b and sheet.page_setup.orientation == "portrait"
    assert book.properties.title == "System logs"
    assert book.properties.created == datetime(2054, 10, 5, 15)
    for fmt in ("csv", "jsonl"):
        body = log_reads.export_body([row], fmt, zone, as_of=as_of)
        assert b"Report information" not in body and b"Entry limit" not in body


def test_a_full_download_says_in_its_name_that_it_is_the_newest_entries():
    """A CSV holds only its table, so its name says where it stops (#4472)."""
    from parishkit.stewardship.audit import log_reads

    as_of = datetime(2054, 10, 5, 15, tzinfo=UTC)
    limit = log_reads.EXPORT_LIMIT
    assert [
        log_reads.export_file_name("csv", as_of, n) for n in (limit - 1, limit)
    ] == [
        "stewardship-logs-20541005-150000Z.csv",
        "stewardship-logs-newest-10000-20541005-150000Z.csv",
    ]


def test_xlsx_download_instant_keeps_its_second_at_a_boundary():
    """A download just before a second states that second everywhere (#2453).

    openpyxl reads a date-time cell back rounded to the millisecond, while
    the file name and Created drop the fraction: an instant 0.4 ms before
    01:08:52 read back as 01:08:52.000 in Downloaded at but 01:08:51 in the
    name. ``download_instant`` truncates the instant to the millisecond
    once, so the name, the cell and Created agree after the round trip.
    """
    from zoneinfo import ZoneInfo

    from openpyxl import load_workbook

    from parishkit.stewardship.audit import log_reads
    from parishkit.stewardship.web.dates import download_instant

    raw = datetime(2026, 11, 30, 1, 8, 51, 999600, tzinfo=UTC)
    as_of = download_instant(raw)
    assert as_of == datetime(2026, 11, 30, 1, 8, 51, 999000, tzinfo=UTC)
    assert download_instant(as_of) == as_of
    assert log_reads.export_file_name("xlsx", as_of, 0) == (
        "stewardship-logs-20261130-010851Z.xlsx"
    )
    for zone in (ZoneInfo("UTC"), ZoneInfo("America/Chicago")):
        book = load_workbook(
            io.BytesIO(log_reads.export_body([], "xlsx", zone, as_of=as_of))
        )
        information = dict(book["Report information"].iter_rows(values_only=True))
        assert information["Downloaded at"] == as_of.astimezone(zone).replace(
            tzinfo=None
        )
        assert book.properties.created == datetime(2026, 11, 30, 1, 8, 51)
