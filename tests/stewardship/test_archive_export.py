"""The campaign archive export's writer (#1018 part (a), slice A1).

Every value is invented: no real Family, pledge or archive is used. The
read-back runs the import's reader in this process (``check_worker.document``
through JSON, as the helper's reply carries it); the PostgreSQL tests cover
the database read and the helper.
"""

import json
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest

from parishkit.stewardship.archive import export
from parishkit.stewardship.archive.check_worker import document
from parishkit.stewardship.archive.export import (
    ArchiveSource,
    ArchiveUnavailable,
    ArchiveWriteRefused,
    FactDay,
    Version,
    archive_cutoff,
    archive_sheets,
    write_source,
)
from parishkit.stewardship.archive.workbook import (
    NOTE_LIMIT,
    build_workbook,
    flagged_notes,
    read_archive,
    save_workbook,
)
from parishkit.stewardship.reports.facts import FactUnavailable, PledgeEdit

ZONE = "America/New_York"
START = date(2054, 10, 4)
COHORT = 40
CONVERTED = datetime(2054, 10, 9, 12, 30, 15, 123456, tzinfo=UTC)


def at(day, hour=14):
    """A UTC instant on a campaign day (14:00 UTC is 10:00 in New York)."""
    return datetime.combine(START, datetime.min.time(), tzinfo=UTC) + timedelta(
        days=day - 1, hours=hour
    )


def version(
    duid, sequence, day, annual=None, frequency=None, cannot_give=None, **extra
):
    """One live version; ``annual`` None is a version with no financial answer."""
    return Version(
        duid,
        sequence,
        at(day, 14 + sequence % 5).replace(microsecond=250000),
        None if annual is None else Decimal(annual),
        frequency,
        cannot_give if annual is not None else None,
        **extra,
    )


def versions():
    """A revision, a zero, a cannot-give, a no-answer and Ministry choices."""
    return (
        version(1001, 1, 1, "1200.00", "monthly", False),
        version(1002, 2, 1, "0.00", None, False),
        version(1003, 3, 2, "0.00", None, True),
        version(1004, 4, 2),
        version(1001, 5, 3, "2400.00", "monthly", False),
        version(
            1005,
            6,
            4,
            "260.25",
            "weekly",
            False,
            ministries={
                "members": {
                    "21": {"join": [105], "leave": []},
                    "20": {"join": [], "leave": [7]},
                },
                "proposed_members": {"p-b": {"join": [105]}},
            },
            ministry_names={"105": "105 Invented Choir", "7": "Invented Ushers"},
        ),
    )


# (first responses, cumulative responses, pledge total) of days 1 to 5.
EXPECTED = (
    (2, 2, "1200.00"),
    (2, 4, "1200.00"),
    (0, 4, "2400.00"),
    (1, 5, "2660.25"),
    (0, 5, "2660.25"),
)


def facts(days=EXPECTED, *, population=True, pledge=True):
    """Fact rows of days 1 to len(days), as the participation graph has them."""
    return tuple(
        FactDay(
            START + timedelta(days=index),
            first,
            cumulative,
            COHORT,
            population,
            pledge,
            Decimal(total) if pledge else None,
        )
        for index, (first, cumulative, total) in enumerate(days)
    )


def source(**changes):
    """A partial campaign through day 5 with consistent facts."""
    values = dict(
        campaign_name="Stewardship 2055",
        campaign_year=2055,
        timezone=ZONE,
        start_date=START,
        cutoff_date=START + timedelta(days=4),
        final=False,
        financial=True,
        versions=versions(),
        facts=facts(),
        converted_at=CONVERTED,
    )
    values.update(changes)
    return ArchiveSource(**values)


def in_process(data, on_timeout=None):
    """The reader's document for ``data``, as the helper's JSON reply carries it."""
    return json.loads(json.dumps(document(data)))


def metadata_of(data):
    """{key: value text} of a written workbook's metadata sheet."""
    import openpyxl

    sheet = openpyxl.load_workbook(BytesIO(data), read_only=True)["metadata"]
    return {row[0]: row[1] for row in sheet.iter_rows(min_row=2, values_only=True)}


def test_the_cutoff_is_the_last_complete_day_capped_and_final_once_closed():
    """Yesterday, capped at the end date; final for closed or archived.

    A campaign closed before its end date gets its final file at once,
    through its last full day (Administrator decision, 2026-10-13, #1018),
    rather than waiting for the end date; today's unfinished day is never
    in it. Once the end date has passed, the cutoff is the end date.
    """
    end = START + timedelta(days=30)
    now = datetime(2054, 10, 9, 3, 0, tzinfo=UTC)  # 23:00 on Oct 8 in New York
    early = date(2054, 10, 7)
    assert archive_cutoff("closed", START, end, ZONE, now) == (early, True)
    assert archive_cutoff("archived", START, end, ZONE, now) == (early, True)
    assert archive_cutoff("active", START, end, ZONE, now) == (early, False)
    # Closed on day 1 has no full day yet; after it, day 1 is the cutoff.
    assert archive_cutoff("closed", START, end, ZONE, at(1)) is None
    assert archive_cutoff("active", START, end, ZONE, at(1)) is None
    later = datetime(2054, 12, 1, tzinfo=UTC)
    assert archive_cutoff("closed", START, end, ZONE, later) == (end, True)
    assert archive_cutoff("active", START, end, ZONE, later) == (end, False)
    assert export.archive_name(2055, True) == "stewardship-2055.xlsx"
    assert export.archive_name(2055, False) == "stewardship-2055-partial.xlsx"


def test_a_written_archive_reads_back_with_this_systems_values():
    """The reader accepts the file; each column follows the export's mapping."""
    written = write_source(source(), check=in_process)
    archive = read_archive(written.data)
    families = {f["family_key"]: f for f in archive.families}
    assert [f["pledge_status"] for f in families.values()] == [
        "pledged",
        "zero",
        "cannot_give",
        "no_answer",
        "pledged",
    ]
    revised = families["duid:1001"]
    assert revised["submission_count"] == 2
    assert revised["annual_pledge"] == Decimal("2400.00")
    assert revised["installment_amount"] == Decimal("200.00")
    assert revised["installment_source"] == "computed"
    assert revised["family_id_system"] == "parishsoft_duid"
    # $260.25 a year in 52 installments is 500.48 cents, shown as $5.00.
    assert families["duid:1005"]["installment_amount"] == Decimal("5.00")
    assert families["duid:1003"]["cannot_give"] is True
    assert families["duid:1003"]["frequency"] is None
    assert families["duid:1004"]["cannot_give"] is None
    assert families["duid:1004"]["annual_pledge"] is None
    assert [
        (
            d["first_submissions"],
            d["cumulative_families"],
            d["cumulative_annual_pledged"],
        )
        for d in archive.daily
    ] == [
        (first, cumulative, Decimal(total)) for first, cumulative, total in EXPECTED[:4]
    ]
    assert archive.metadata["active_families"] == COHORT
    assert archive.metadata["is_final"] is False
    assert archive.metadata["as_of"] == source().cutoff
    assert archive.metadata["converted_at"] == CONVERTED.replace(microsecond=0)
    assert archive.metadata["campaign_last_submission_date"] == START + timedelta(
        days=3
    )
    assert archive.ministry_rows == 3
    assert archive.notes == {}
    assert (written.name, written.families, written.submissions) == (
        "stewardship-2055-partial.xlsx",
        5,
        6,
    )


def test_ministry_rows_number_members_by_duid_then_proposed_members():
    """Slots: Members by ascending DUID, then proposed Members by key."""
    rows = archive_sheets(source())[3]
    assert [
        (
            r["member_slot"],
            r["member_id"],
            r["ministry"],
            r["ministry_code"],
            r["response"],
        )
        for r in rows
    ] == [
        (1, 20, "7", None, "leave"),
        (2, 21, "105", "105", "join"),
        (3, None, "105", "105", "join"),
    ]


def asked(*answers):
    """Three own questions of the parish with these answers, as a version holds them."""
    words = ("I want a visit", "How do you come to Mass?", "What should we ask?")
    return tuple(zip(words, answers, strict=True))


def with_answers():
    """``versions`` with answers. Family 1001's first ones count no more."""
    given = {
        1: asked("Ticked", "By car", "Earlier"),
        5: asked("Not ticked", "On foot", "=1+1\r\nand more"),
        6: asked("Ticked", "No answer", "Later\uffff"),
    }
    none = asked("Not ticked", "No answer", "No answer")
    return tuple(
        replace(v, parish_answers=given.get(v.sequence, none)) for v in versions()
    )


def test_the_parishs_own_questions_have_a_sheet_of_their_own():
    """Each Family's last answers in the parish's order, in a file of version 1.1; the
    rest of the file is as without them."""
    import openpyxl

    written = write_source(source(versions=with_answers()), check=in_process)
    book = openpyxl.load_workbook(BytesIO(written.data))
    assert book.sheetnames == [
        "README",
        "families",
        "submissions",
        "daily",
        "ministry_responses",
        "parish_answers",
        "metadata",
    ]
    rows = list(book["parish_answers"].iter_rows(values_only=True))
    assert rows[0] == ("family_key", "question", "answer")
    assert rows[1:4] == [
        ("duid:1001", "I want a visit", "Not ticked"),
        ("duid:1001", "How do you come to Mass?", "On foot"),
        ("duid:1001", "What should we ask?", "=1+1\nand more"),
    ]
    assert rows[4:7] == [
        ("duid:1002", *pair) for pair in with_answers()[1].parish_answers
    ]
    assert rows[-1] == ("duid:1005", "What should we ask?", "Later\ufffd")
    assert len(rows) == 1 + 5 * 3
    assert "Earlier" not in str(rows)
    values = metadata_of(written.data)
    assert values["schema_version"] == "1.1"
    assert values["count.parish_answer_rows"] == "15"
    archive = read_archive(written.data)
    plain = read_archive(write_source(source(), check=in_process).data)
    assert (archive.families, archive.daily) == (plain.families, plain.daily)
    assert archive.other_counts == {}


def test_a_campaign_that_asks_nothing_has_the_file_it_always_had():
    """Version 1.0, without the sheet, its count or a word of it."""
    data = write_source(source(), check=in_process).data
    values = metadata_of(data)
    assert values["schema_version"] == "1.0"
    assert "count.parish_answer_rows" not in values
    with zipfile.ZipFile(BytesIO(data)) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    assert not any(b"parish_answers" in part for part in parts.values())
    assert sum(name.startswith("xl/worksheets/") for name in parts) == 6


@pytest.mark.parametrize("alike", [True, False], ids=["alike", "all different"])
def test_a_large_parishs_answers_fit_the_reader(alike):
    """1,000 Families with ten questions: neither too compressible nor too large for
    the reader's package limits, and every row counted."""

    def pairs(family):
        """One Family's ten answers, the longest a form takes unless ``alike``."""
        return tuple(
            (
                f"{number} " + "q" * 298,
                "No answer" if alike else f"{family} {number} ".ljust(500, "ẽ"),
            )
            for number in range(10)
        )

    many = tuple(
        Version(1 + n, 1 + n, at(1), None, None, None, parish_answers=pairs(n))
        for n in range(1000)
    )
    days = tuple(
        replace(day, first_responses=0, cumulative_responses=1000, pledge_total=None)
        for day in facts(pledge=False)
    )
    days = (replace(days[0], first_responses=1000), *days[1:])
    days = tuple(replace(day, cohort_denominator=1000) for day in days)
    written = write_source(
        source(versions=many, facts=days, financial=False), check=in_process
    )
    assert metadata_of(written.data)["count.parish_answer_rows"] == "10000"


def test_a_final_file_is_as_of_its_last_submission():
    """A closed campaign's file is final, named so, and as of its last answer."""
    final = source(final=True)
    written = write_source(final, check=in_process)
    archive = read_archive(written.data)
    assert archive.metadata["is_final"] is True
    assert archive.metadata["as_of"] == at(4, 14 + 6 % 5)
    assert written.name == "stewardship-2055.xlsx"


def test_retries_write_identical_bytes_and_a_new_request_a_new_checksum():
    """The re-pack pins every time, so only converted_at can change the bytes."""
    first = write_source(source(), check=in_process)
    again = write_source(source(), check=in_process)
    assert first.data == again.data and first.sha256 == again.sha256
    later = write_source(
        source(converted_at=CONVERTED + timedelta(days=1)), check=in_process
    )
    assert later.sha256 != first.sha256


def test_the_repack_ignores_openpyxls_save_times():
    """Two saves with different document times re-pack to the same bytes."""
    as_of = datetime(2054, 10, 8, 4, 0, tzinfo=UTC)
    books = [build_workbook([], {}) for _ in range(2)]
    books[0].properties.created = datetime(2001, 1, 1)
    books[1].properties.created = datetime(2002, 2, 2)
    assert save_workbook(books[0]) != save_workbook(books[1])
    data = save_workbook(books[0], as_of=as_of)
    assert data == save_workbook(books[1], as_of=as_of)
    with zipfile.ZipFile(BytesIO(data)) as package:
        names = package.namelist()
        assert names[0] == "[Content_Types].xml"
        assert names[1:] == sorted(names[1:])
        assert {info.date_time for info in package.infolist()} == {
            (2054, 10, 8, 4, 0, 0)
        }
        core = package.read("docProps/core.xml").decode()
    assert core.count("2054-10-08T04:00:00Z") == 2


def test_an_unavailable_pledge_total_is_left_unchecked_with_a_note():
    """A day whose facts have no pledge total is not a disagreement."""
    days = facts()
    days = (
        *days[:2],
        replace(days[2], pledge_available=False, pledge_total=None),
        *days[3:],
    )
    written = write_source(source(facts=days), check=in_process)
    assert written.unchecked == {"population": 0, "pledge": 1}
    notes = read_archive(written.data).notes
    assert list(notes.values()) == [
        "The pledge total of 1 day(s) was unavailable in the report's facts "
        "and was not checked against them."
    ]


def test_an_unavailable_population_is_left_unchecked_with_a_note():
    """A day whose population is unavailable is skipped, never compared."""
    days = facts()
    days = (replace(days[0], population_available=False, first_responses=0), *days[1:])
    written = write_source(source(facts=days), check=in_process)
    assert written.unchecked == {"population": 1, "pledge": 0}
    assert "population of 1 day(s)" in next(
        iter(read_archive(written.data).notes.values())
    )


def test_the_cutoff_days_population_must_be_available():
    """active_families needs the cutoff day's cohort denominator."""
    days = facts()
    days = (*days[:4], replace(days[4], population_available=False))
    with pytest.raises(FactUnavailable):
        write_source(source(facts=days), check=in_process)


@pytest.mark.parametrize(
    "days",
    [
        # Day 2's cumulative pledge disagrees.
        (*EXPECTED[:1], (2, 4, "1300.00"), *EXPECTED[2:]),
        # Day 3 counts a first response the file does not have (a Family
        # whose first answer came before it entered the cohort).
        (*EXPECTED[:2], (1, 5, "2400.00"), *EXPECTED[3:]),
        # A response after the last submission day.
        (*EXPECTED[:4], (1, 6, "2660.25")),
        # A missing fact row.
        EXPECTED[:4],
    ],
)
def test_a_fact_disagreement_fails_the_generation(days):
    """No file is offered when the derived series disagrees with the facts."""
    with pytest.raises(FactUnavailable):
        write_source(source(facts=facts(days)), check=in_process)


def test_without_the_financial_module_pledges_are_blank_and_totals_zero():
    """No financial answer anywhere: no_answer, zero totals and one note."""
    plain = tuple(
        replace(v, annual_pledge=None, frequency=None, cannot_give=None)
        for v in versions()
    )
    days = facts(tuple((f, c, "0") for f, c, _ in EXPECTED), pledge=False)
    written = write_source(
        source(versions=plain, facts=days, financial=False), check=in_process
    )
    archive = read_archive(written.data)
    assert {f["pledge_status"] for f in archive.families} == {"no_answer"}
    assert {d["cumulative_annual_pledged"] for d in archive.daily} == {Decimal(0)}
    assert list(archive.notes.values()) == [
        "The campaign collected no pledges (no financial module), so the pledge "
        "columns are blank and the daily pledge totals are zero."
    ]


def test_families_outside_the_cohort_are_counted_and_noted():
    """count.outside_cohort and its note; the reader keeps both."""
    written = write_source(source(outside_cohort=2), check=in_process)
    archive = read_archive(written.data)
    assert archive.other_counts == {"count.outside_cohort": "2"}
    assert "outside the campaign's historical cohort" in next(
        iter(archive.notes.values())
    )


def test_late_submissions_are_counted_and_noted_with_the_end_date():
    """Submissions dated after the end date were entered after the close.

    With an end date of day 3, the day 4 version is late (#2298): the file
    keeps it on its own day in every sheet, counts it in
    count.late_submissions and names the end date in a note, and the
    reader keeps both. Without a late one there is neither.
    """
    end = START + timedelta(days=2)
    written = write_source(source(end_date=end), check=in_process)
    archive = read_archive(written.data)
    assert archive.other_counts == {"count.late_submissions": "1"}
    (note,) = archive.notes.values()
    assert note.startswith(
        "1 submission(s), the submissions rows dated after 2054-10-06 (the "
        "campaign's end date), were entered by Staff after the campaign closed"
    )
    plain = write_source(source(), check=in_process)
    assert written.data != plain.data
    # The same sheets otherwise: the late row stays on its own day.
    assert archive_sheets(source(end_date=end)) == archive_sheets(source())
    for unlate in (source(end_date=START + timedelta(days=4)), source()):
        assert (
            read_archive(write_source(unlate, check=in_process).data).other_counts == {}
        )


def answered(amount, frequency=None, cannot_give=False, edit=None, sequence=5, **extra):
    """A ``Version`` as the database read makes it, of Family 1001 on day 3."""
    row = {
        "family__family_duid": 1001,
        "campaign_sequence": sequence,
        "submitted_at": at(3),
        "annual_pledge": Decimal(amount),
    }
    answer = {
        "frequency": frequency,
        "cannot_give": cannot_give,
        "ministries": {},
        "ministry_names": {},
    }
    return export._version(row, answer, edit, **extra)


@pytest.mark.parametrize(
    "own,edit,held,corrected",
    [
        # Another amount, another frequency, and both.
        (("900", "monthly"), ("2000", "monthly"), ("2000", "monthly", False), True),
        (("900", "monthly"), ("900", "annual"), ("900", "annual", False), True),
        (("900", "monthly"), ("2000", "annual"), ("2000", "annual", False), True),
        # Cannot contribute edited into a pledge, and a pledge into none.
        (("0", None, True), ("500", "annual"), ("500", "annual", False), True),
        (("900", "monthly"), ("0", None), ("0", None, False), True),
        # The same pledge: only the share methods changed, which aren't held.
        (("900", "monthly"), ("900.00", "monthly"), ("900", "monthly", False), False),
        (("0", None, True), ("0", None), ("0", None, True), False),
    ],
)
def test_a_version_says_whether_staff_corrected_its_pledge(own, edit, held, corrected):
    """From the reviewed response on, and only where the file's pledge differs."""
    edit = PledgeEdit(5, Decimal(edit[0]), edit[1])
    for sequence in (5, 6):
        found = answered(*own, edit=edit, sequence=sequence)
        assert (found.annual_pledge, found.frequency, found.cannot_give) == (
            Decimal(held[0]),
            *held[1:],
        )
        assert found.corrected is corrected
    earlier = answered(*own, edit=edit, sequence=4)
    assert earlier.annual_pledge == Decimal(own[0]) and not earlier.corrected
    assert not answered(*own).corrected


def test_a_later_answer_that_repeats_the_edit_is_the_familys_own():
    """The Family sends staff's pledge back: that version isn't corrected, the
    earlier one is, and the Family counts once."""
    edit = PledgeEdit(5, Decimal("2000"), "annual")
    earlier = answered("900", "monthly", edit=edit, sequence=5)
    later = answered("2000", "annual", edit=edit, sequence=6)
    assert (earlier.corrected, later.corrected) == (True, False)
    assert earlier.annual_pledge == later.annual_pledge
    assert export.corrected_families(source(versions=(earlier, later))) == 1


def test_a_corrected_pledge_of_a_form_without_the_box_leaves_it_blank():
    """Nobody was asked (#1063), so ``cannot_give`` says nothing."""
    edit = PledgeEdit(5, Decimal("500"), "annual")
    found = answered("0", edit=edit, box=False)
    assert found.corrected and found.annual_pledge == Decimal("500")
    assert found.cannot_give is None


def test_corrected_pledges_are_counted_once_per_family_and_noted():
    """Family 1001's two versions and Family 1005's one are two Families (#4326).

    Nothing but the metadata differs, the reader keeps both rows, and the note
    is neither flagged on Past campaigns nor cut on Campaign comparison.
    """
    changed = tuple(
        replace(v, corrected=v.family_duid in (1001, 1005)) for v in versions()
    )
    written = write_source(source(versions=changed), check=in_process)
    archive = read_archive(written.data)
    assert archive.other_counts == {"count.corrected_pledges": "2"}
    (note,) = archive.notes.values()
    assert note.startswith("Families whose pledge parish staff corrected: 2. ")
    assert "even where the Family had answered otherwise" in note
    assert len(note) <= NOTE_LIMIT
    assert flagged_notes(archive) == []
    assert metadata_of(written.data)["schema_version"] == "1.0"
    assert archive_sheets(source(versions=changed)) == archive_sheets(source())


def test_the_last_years_notes_come_before_and_after_the_corrected_one():
    """Late, corrected and outside the cohort: each count has its own note."""
    changed = tuple(replace(v, corrected=v.sequence == 5) for v in versions())
    many = source(
        versions=changed, end_date=START + timedelta(days=2), outside_cohort=1
    )
    archive = read_archive(write_source(many, check=in_process).data)
    assert archive.other_counts == {
        "count.outside_cohort": "1",
        "count.late_submissions": "1",
        "count.corrected_pledges": "1",
    }
    late, corrected, outside = (archive.notes[key] for key in sorted(archive.notes))
    assert "(Late)" in late and "corrected: 1." in corrected
    assert "outside the campaign's historical cohort" in outside


def test_a_file_without_corrected_pledges_is_the_file_it_always_was():
    """The metadata sheet's keys, in order, as before the corrected rows; a past
    file's bytes depend on nothing else that this could change."""
    data = write_source(source(), check=in_process).data
    assert list(metadata_of(data)) == [
        "schema",
        "schema_version",
        "campaign_name",
        "campaign_year",
        "is_final",
        "as_of",
        "timezone",
        "campaign_start_date",
        "campaign_last_submission_date",
        "active_families",
        "active_families_provenance",
        "source_system",
        "source_files",
        "converted_at",
        "converter",
        "dedup_rule",
        "count.families",
        "count.rows_read",
        "count.unattributed_rows",
        "count.ministry_response_rows",
    ]
    with zipfile.ZipFile(BytesIO(data)) as package:
        assert not any(
            b"corrected_pledges" in package.read(n) for n in package.namelist()
        )


def test_no_respondent_means_nothing_to_export():
    """An archive needs at least one Family."""
    with pytest.raises(ArchiveUnavailable):
        write_source(source(versions=()), check=in_process)


def test_a_read_back_refusal_offers_no_file():
    """The reader's problems are kept for the log; no file is returned."""
    problem = {"code": "family", "rule": "a rule", "sheet": "families", "cell": "A2"}

    def refuse(data, on_timeout=None):
        """A reader that refuses every file."""
        return {"valid": False, "problems": [problem], "more_problems": 0}

    with pytest.raises(ArchiveWriteRefused) as refused:
        write_source(source(), check=refuse)
    assert refused.value.problems == [problem]
    assert "rule" not in str(refused.value)


def test_metadata_names_this_system_as_the_source():
    """The provenance, converter and dedup rule this system writes."""
    values = metadata_of(write_source(source(), check=in_process).data)
    assert values["source_system"] == export.SOURCE_SYSTEM
    assert values["source_files"] == export.SOURCE_FILES
    assert values["converter"] == export.CONVERTER
    assert values["dedup_rule"] == export.DEDUP_RULE
    assert values["active_families_provenance"].endswith("through day 5")
    assert "column_mapping.01" not in values
