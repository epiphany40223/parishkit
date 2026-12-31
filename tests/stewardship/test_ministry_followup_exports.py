"""Member contact details on follow-up requests, and Export these requests (#1157).

The Members joining and Members leaving lists were retired: each follow-up
request's page shows its Member's contact details, and the follow-up queue's
Export these requests downloads its filtered set with them. These checks need
no database; the PostgreSQL tests cover scope and the real SQL.
"""

import csv
import io
from datetime import UTC, date, datetime
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from openpyxl import load_workbook

from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.audit.schemas import (
    Action,
    ContextKind,
    Outcome,
    sanitize,
)
from parishkit.stewardship.pipeline import Decision, Placement, Stage
from parishkit.stewardship.reports import (
    ministry_contacts,
    ministry_followup_exports,
    ministry_worklist,
    pdf_design,
)
from parishkit.stewardship.reports.file_filters import NARROWED
from parishkit.stewardship.reports.information_rendering import (
    information_records,
    render_information,
)
from parishkit.stewardship.reports.ministry_followup import SORTING, FollowupQuery
from parishkit.stewardship.reports.ministry_followup_exports import (
    CARD_LINES,
    HEADINGS,
    LEADER_LEAVES_OUT,
    MORE_NOTES,
    _choices,
    notes_cell,
    queue_document,
)
from parishkit.stewardship.reports.ministry_worklist import (
    WorklistQuery,
    state_lines,
)
from parishkit.stewardship.reports.pdf_design import PdfFrame
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.tables import report_table

from .test_empty_worklist_exports import stub_reads
from .test_ministry_table_columns import ministry_page

SUBMITTED = datetime(2054, 10, 5, 14, 30, tzinfo=UTC)
PERIOD = "January 1, 2055 – December 31, 2055"
CONTACTED = datetime(2054, 10, 7, 16, 0, tzinfo=UTC)
CHICAGO = ZoneInfo("America/Chicago")
JOIN, LEAVE, BARE, PROPOSED = (str(uuid4()) for _ in range(4))


def row(request_id, **values):
    """One queue row as ``followup_page`` shapes it."""
    return {
        "id": request_id,
        "member_name": "Example, Pat",
        "member_duid": 12345,
        "ministry_name": "Choir",
        "ministry_duid": 9,
        "action": "join",
        "cannot_serve": False,
        "state": "new",
        "state_label": "New",
        "outcome_label": "",
        # The worklist's placement and words for its stage
        # (ministry_worklist.place).
        "placement": Placement(Stage.TO_REVIEW),
        "stage_label": "To review",
        "decision_label": "",
        "reviewed_ministry_name": None,
        "submitted_at": SUBMITTED,
        "last_contact_at": None,
    } | values


def join_details(**values):
    """A join request's details as ``request_contacts`` returns them."""
    return {
        "kind": "join",
        "ministry_duid": 9,
        "proposed": False,
        "proposed_id": None,
        "member_duid": 12345,
        "email_visibility": "available",
        "emails": ["pat@example.org"],
        "phone_visibility": "not_published",
        "phones": {},
        "address_lines": ["1 Example Street", "Exampleton, IN 46000"],
        "gender": "Female",
        "age": 41,
        "report_date": "2054-10-05",
    } | values


def leave_details(**values):
    """A leave request's details: role, plus the packet's email and phones."""
    return {
        "kind": "leave",
        "ministry_duid": 9,
        "proposed": False,
        "proposed_id": None,
        "member_duid": 23456,
        "email_visibility": "not_published",
        "emails": [],
        "phone_visibility": "available",
        "phones": {"mobile": "3175550100"},
        "current_role": "Member",
        "report_date": "2054-10-05",
    } | values


def result(rows):
    """The queue's whole selection for ``rows``."""
    return {
        "rows": rows,
        "total": len(rows),
        "metadata": {"name": "Renewal", "source_as_of": SUBMITTED},
    }


def document(roster=False, lean=False, notes=None, **changes):
    """A queue export with a join, a leave, a request without details and a
    Member the Family added on the form; ``roster`` is a Staff reader's file
    (the roster-entry columns), ``lean`` a Ministry leader's report details
    (#2406), ``notes`` the Notes cells, ``changes`` override the third row."""
    rows = [
        row(JOIN, last_contact_at=CONTACTED),
        row(
            LEAVE,
            member_name="Sample, Lee",
            member_duid=23456,
            action="leave",
            cannot_serve=True,
            state="resolved",
            state_label="Resolved",
            outcome_label="Stayed in the Ministry",
            placement=Placement(Stage.IGNORED, Decision.IGNORED),
            stage_label="Ignored",
            decision_label="Ignored: Stayed in the Ministry",
        ),
        row(
            BARE,
            member_name="Gone, Old",
            member_duid=34567,
            state="resolved",
            placement=Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED_EDITED),
            stage_label="To enter by hand",
            decision_label="Accepted (edited)",
            reviewed_ministry_name="Food pantry",
            **changes,
        ),
        row(PROPOSED, member_name="New, Kid", member_duid=None),
    ]
    contacts = {
        JOIN: join_details(),
        LEAVE: leave_details(),
        PROPOSED: join_details(proposed=True, proposed_id="p-1", member_duid=None),
    }
    return queue_document(
        result(rows),
        contacts,
        FollowupQuery(search="private"),
        parish_name="Example Parish",
        requested_at=SUBMITTED,
        zone=CHICAGO,
        notes=notes,
        roster=roster,
        lean=lean,
        period=PERIOD,
    )


def test_each_note_is_on_a_line_with_its_day(monkeypatch):
    """Newest first, in the file's zone and the parish's date format (#4244)."""
    late = datetime(2054, 10, 8, 3, 0, tzinfo=UTC)
    found = [(late, "=Wants to start after Easter\nor later"), (CONTACTED, "Called")]
    with dates.using("us_long"):
        cell = notes_cell(found, CHICAGO)
    assert cell == (
        "Oct 7, 2054: =Wants to start after Easter\nor later\nOct 7, 2054: Called"
    )
    built = document(notes={JOIN: cell})
    lines = [dict(zip(built.headings, line, strict=True)) for line in built.rows]
    assert [line["Notes"] for line in lines] == [cell, "", "", ""]
    drawn, draw = [], pdf_design.Canvas.text

    def keep(canvas, x, y, value, *args, **kwargs):
        """Note each text drawn, then draw it."""
        drawn.append(str(value))
        return draw(canvas, x, y, value, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", keep)
    files = {}
    for fmt in ("csv", "xlsx", "pdf"):
        output = io.BytesIO()
        render_information(built, output, format=fmt)
        files[fmt] = output.getvalue()
    text = files["csv"].decode("utf-8-sig")
    notes_at = built.headings.index("Notes")
    assert cell in [row[notes_at] for row in csv.reader(io.StringIO(text))]
    sheet = load_workbook(io.BytesIO(files["xlsx"])).worksheets[0]
    assert cell in [line[notes_at].value for line in sheet.iter_rows()]
    # The PDF wraps lines, so its words are compared.
    assert " ".join(cell.split()) in " ".join(" ".join(drawn).split())


def test_notes_too_long_for_a_cell_say_where_the_rest_is():
    """A spreadsheet would drop what is past its limit without a word."""
    found = [(CONTACTED, f"{number} " + "x" * 4998) for number in range(9)]
    cell = notes_cell(found, CHICAGO)
    assert len(cell) < 32_767 and cell.endswith(MORE_NOTES)
    assert ": 5 " in cell and ": 6 " not in cell
    assert MORE_NOTES not in notes_cell(found[:6], CHICAGO)


def test_the_file_holds_the_queue_columns_then_the_contact_details():
    """The worklist's columns in the pipeline's words (Stage, Decision and
    Reviewer's value, #1684) with the roster-entry columns (R39 finding 2),
    then contacts.

    Submitted follows Request (#4386): the file is what stays of the campaign
    once its site is gone, and nothing else in it says when a Family asked.
    Every format carries exactly these headings (``test_export_columns``).
    """
    built = document()
    # A leader's file has neither who decided last nor when (#4322).
    last = ("Last decision", "Last decision at")
    assert HEADINGS[16:18] == last
    assert built.headings == tuple(name for name in HEADINGS if name not in last)
    assert built.headings[:17] == (
        "Member",
        "Member DUID",
        "ParishSoft status",
        "Family",
        "Family DUID",
        "Ministry to enter",
        "Ministry",
        "Request",
        "Submitted",
        "Stage",
        "Decision",
        "Reviewer's value",
        "Replaced by a later response",
        "Entered by",
        "Entered at",
        "Last contact",
        "Notes",
    )
    assert HEADINGS[-1] == "Current Ministry role"
    joined, left, bare, proposed = (
        dict(zip(built.headings, line, strict=True)) for line in built.rows
    )
    assert joined["Submitted"] == SUBMITTED.astimezone(CHICAGO)
    assert joined["Email"] == "pat@example.org"
    # A leader's view of an unpublished value never shows it.
    assert joined["Phones"] == "Not published"
    assert joined["Known primary Family address"] == (
        "1 Example Street\nExampleton, IN 46000"
    )
    assert (joined["Gender"], joined["Age"]) == ("Female", 41)
    assert joined["Current Ministry role"] == ""
    assert joined["Last contact"] == CONTACTED.astimezone(CHICAGO)
    # A leave has its role and the packet's email and phones, no join details.
    assert left["Request"] == "Leave (cannot participate)"
    assert (left["Stage"], left["Decision"], left["Reviewer's value"]) == (
        "Ignored",
        "Ignored: Stayed in the Ministry",
        "",
    )
    # Nobody has decided it yet: its Decision says so (#2412).
    assert (joined["Stage"], joined["Decision"]) == ("To review", "To review")
    # An Edit's Ministry is the Reviewer's value.
    assert (bare["Stage"], bare["Decision"], bare["Reviewer's value"]) == (
        "To enter by hand",
        "Accepted (edited)",
        "Join Food pantry",
    )
    assert left["Email"] == "Not published"
    assert left["Phones"].startswith("mobile: ")
    assert left["Current Ministry role"] == "Member"
    assert left["Gender"] == left["Age"] == left["Known primary Family address"] == ""
    assert left["Last contact"] == "None recorded"
    # Details the report could not read say so rather than leave a gap,
    # only in the cells a join has.
    assert bare["Email"] == bare["Phones"] == bare["Age"] == "Unavailable"
    assert bare["Current Ministry role"] == ""
    assert proposed["Member DUID"] == "New Member"
    # A Ministry leader's file (no ``roster``) leaves the roster-entry
    # columns blank.
    assert all(
        line[name] == ""
        for line in (joined, left, bare, proposed)
        for name in ("Family", "Family DUID", "Entered by", "Entered at")
    )


def test_a_staff_file_carries_the_roster_entry_columns():
    """Staff's file names each request's Family and, for a roster change,
    whether a later response replaced it and who marked it entered, and
    when; a Member no longer in ParishSoft has their status (R39 finding 2,
    the retired Roster changes to enter file's columns)."""
    marked = datetime(2054, 10, 9, 15, 0, tzinfo=UTC)
    built = document(
        roster=True,
        family_name="Gone, Old and Ann",
        family_duid=4321,
        latest=False,
        roster_entered=True,
        roster_by="",
        roster_at=marked,
        source_mark=("Deceased in ParishSoft", "reason"),
    )
    joined, _left, bare, _proposed = (
        dict(zip(built.headings, line, strict=True)) for line in built.rows
    )
    assert (bare["Family"], bare["Family DUID"]) == ("Gone, Old and Ann", "4321")
    assert bare["ParishSoft status"] == "Deceased in ParishSoft"
    assert bare["Replaced by a later response"] == "Yes"
    assert bare["Entered by"] == "Former portal user"
    assert bare["Entered at"] == marked.astimezone(CHICAGO)
    assert joined["Replaced by a later response"] == joined["Entered by"] == ""


def test_a_leader_file_blanks_the_roster_entry_cells_the_rows_carry():
    """A Ministry leader's file (``roster=False``) leaves every roster-entry
    cell blank even when its rows carry the values (R39 review): Family,
    Family DUID, Replaced by a later response, Entered by and Entered at."""
    built = document(
        family_name="Gone, Old and Ann",
        family_duid=4321,
        latest=False,
        roster_entered=True,
        roster_by="staff@example.org",
        roster_at=datetime(2054, 10, 9, 15, 0, tzinfo=UTC),
    )
    bare = dict(zip(built.headings, built.rows[2], strict=True))
    assert bare["Stage"] == "To enter by hand"
    for name in (
        "Family",
        "Family DUID",
        "Replaced by a later response",
        "Entered by",
        "Entered at",
    ):
        assert bare[name] == "", name


def test_the_file_names_its_scope_and_privacy_but_no_internal_reference():
    """Report details carry the filters in words and the privacy line, never ids,
    and never the search text, which may name a Family (#4277)."""
    built = document()
    labels = dict(built.metadata)
    assert labels["Report"] == "Ministry follow-up requests"
    assert labels["Matching results"] == "4"
    assert labels["Display time zone"] == "America/Chicago"
    assert "Sensitive parish information" in labels["Privacy"]
    assert labels["Filters"] == f"Ministry: Every Ministry. {NARROWED}"
    assert "private" not in str(built)
    text = str(built.rows)
    assert all(request_id not in text for request_id in (JOIN, LEAVE, PROPOSED))
    assert "p-1" not in text


# The report details a Ministry leader's file leaves out (#2406, #4334).
LEFT_OUT = {
    "Commitment period",
    "Display time zone",
    "Age reference date",
    "Matching results",
    "Filters",
    "Privacy",
    "Contacts",
    "Addresses",
    "Text representation",
}


def details_sheet(built):
    """The XLSX file's Report information labels, top to bottom."""
    from openpyxl import load_workbook

    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    return [row[0].value for row in book["Report information"].iter_rows()]


def test_a_leaders_file_leaves_out_the_audit_details():
    """A Ministry leader's file keeps only the report, parish, campaign and
    times (Administrator decision, 2026-11-09, #2406); Staff's file keeps
    every detail, unchanged, to audit it. The rows and columns are the same
    as a leader's file had before. A leader's file is never a roster file
    (``export_body`` sets ``lean`` exactly when ``roster`` is off)."""
    assert LEADER_LEAVES_OUT == LEFT_OUT
    staff, lean = document(roster=True), document(lean=True)
    assert set(dict(staff.metadata)) >= LEFT_OUT - {"Text representation"}
    assert [label for label, _ in lean.metadata] == [
        "Report",
        "Parish",
        "Campaign",
        "Source as of",
        "Requested at",
    ]
    before = document()
    assert (lean.headings, lean.rows) == (before.headings, before.rows)
    # XLSX: the Report information sheet.
    assert set(details_sheet(staff)) >= LEFT_OUT
    assert details_sheet(lean) == [label for label, _ in lean.metadata]
    # PDF: the page frame names no zone and draws no privacy line, and the
    # About this report card has no count tile and no left-out detail. Its
    # times keep the zone's abbreviation, so they are never ambiguous.
    frame = PdfFrame.for_document(lean)
    assert frame.notice == "" and "America/Chicago" not in frame.stamp
    assert frame.stamp.endswith(" CDT"), frame.stamp
    assert "America/Chicago" in PdfFrame.for_document(staff).stamp
    assert "Sensitive parish" in PdfFrame.for_document(staff).notice
    card = next(iter(information_records(lean)))
    assert card.stats == ()
    assert not LEFT_OUT & {label for label, _ in card.fields}
    # Nor a line about the filters under its title (#4277).
    assert lean.frame_details == () and staff.frame_details
    staff_card = next(iter(information_records(staff)))
    assert dict(staff_card.stats) == {"Matching results": "4"}
    output = io.BytesIO()
    render_information(lean, output, format="pdf")
    assert output.getvalue().startswith(b"%PDF-")


@pytest.mark.parametrize(
    ("roles", "lean"),
    [
        ({"ministry_leader"}, True),
        # Staff or an Administrator who also leads a Ministry gets the full
        # file: ``is_leader`` means a Ministry leader only (#2406).
        ({"staff", "ministry_leader"}, False),
        ({"administrator", "ministry_leader"}, False),
        ({"staff"}, False),
    ],
)
def test_only_a_leader_only_reader_gets_the_lean_file(monkeypatch, roles, lean):
    """``export_body`` builds the lean document, for every format, exactly
    for a reader who is a Ministry leader and neither Staff nor an
    Administrator, and the roster file exactly for the others. Only theirs is
    given the commitment period, in the parish's date format (#4334)."""
    built = []

    def capture(*args, **options):
        """Record the document's options and stop the export there."""
        built.append(options)
        raise LookupError("stop here")

    patch = monkeypatch.setattr
    patch(ministry_followup_exports, "read_rows", lambda *args: result([]))
    patch(ministry_followup_exports, "request_contacts", lambda *args: {})
    patch(ministry_followup_exports, "family_keys", lambda rows: None)
    stub_reads(monkeypatch, ministry_followup_exports, date_format="iso")
    patch(ministry_followup_exports, "queue_document", capture)
    principal = Principal(uuid4(), frozenset(roles), frozenset({9}))
    for fmt in ("csv", "xlsx", "pdf"):
        with pytest.raises(LookupError):
            ministry_followup_exports.export_body(
                uuid4(), WorklistQuery(stage="all"), principal, fmt, CHICAGO, {}
            )
    period = "" if lean else "2055-01-01 – 2055-12-31"
    assert [
        (options["lean"], options["roster"], options["period"]) for options in built
    ] == [(lean, not lean, period)] * 3


def test_a_leaders_file_has_no_note_on_escaped_characters():
    """A value with a character the formats escape gives Staff's XLSX and
    PDF the Text representation note; a leader's file leaves it out."""
    odd = {"ministry_name": "Odd\x07Name"}
    staff, lean = document(**odd), document(lean=True, **odd)
    assert "Text representation" in details_sheet(staff)
    assert "Text representation" not in details_sheet(lean)
    labels = [
        {label for label, _ in next(iter(information_records(built))).fields}
        for built in (staff, lean)
    ]
    assert "Text representation" in labels[0]
    assert "Text representation" not in labels[1]


def test_the_csv_holds_no_report_details_for_either_reader():
    """The CSV is exactly the table for every reader (#966), so a leader's
    lean CSV is byte for byte Staff's for the same rows (#2406)."""

    def csv_bytes(built):
        """The rendered CSV."""
        output = io.BytesIO()
        render_information(built, output, format="csv")
        return output.getvalue()

    full = csv_bytes(document())
    assert full == csv_bytes(document(lean=True))
    assert not any(label.encode() in full for label in LEFT_OUT - {"Contacts"})


@pytest.mark.parametrize("reader", ["leader", "staff"])
def test_an_undecided_request_reads_to_review_in_every_format(reader):
    """A request nobody has decided reads To review in its Decision column,
    as its Stage does, in the CSV, the XLSX and the PDF, for a Ministry
    leader's file and Staff's alike (the Administrator, 2026-11-09, #2412).
    A decided request keeps its own words, and a History or Confirmed one
    nobody decided keeps a blank Decision, since none is due."""
    from openpyxl import load_workbook

    built = document(roster=reader == "staff", lean=reader == "leader")
    column = HEADINGS.index("Decision")
    decisions = [
        "To review",
        "Ignored: Stayed in the Ministry",
        "Accepted (edited)",
        "To review",
    ]
    output = io.BytesIO()
    render_information(built, output, format="csv")
    lines = list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))
    assert [line[column] for line in lines[1:]] == decisions
    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    sheet = next(name for name in book.sheetnames if name != "Report information")
    cells = [row[column].value for row in book[sheet].iter_rows(min_row=2)]
    assert cells == decisions
    # The PDF's cards hold the same cells, leaving out only blank ones.
    cards = list(information_records(built))[1:]
    assert [dict(card.fields)["Decision"] for card in cards] == decisions
    rows = [
        row(str(uuid4()), placement=Placement(stage), stage_label=stage.label)
        for stage in (Stage.HISTORY, Stage.CONFIRMED)
    ]
    undecided = queue_document(
        result(rows),
        {},
        FollowupQuery(),
        parish_name="P",
        requested_at=SUBMITTED,
        zone=CHICAGO,
        lean=reader == "leader",
    )
    assert [line[column] for line in undecided.rows] == ["", ""]


def test_an_unreadable_leave_leaves_the_join_cells_blank():
    """Only the cells a leave has say Unavailable."""
    built = queue_document(
        result([row(BARE, action="leave")]),
        {},
        FollowupQuery(),
        parish_name="P",
        requested_at=SUBMITTED,
        zone=CHICAGO,
    )
    (line,) = (dict(zip(built.headings, line, strict=True)) for line in built.rows)
    assert line["Email"] == line["Phones"] == "Unavailable"
    assert line["Current Ministry role"] == "Unavailable"
    assert line["Gender"] == line["Age"] == line["Known primary Family address"] == ""


def test_request_history_notes_that_values_are_current():
    """With replaced and withdrawn requests, the file says what the rows mean."""

    def labels(history):
        """The report details of a file for this history choice."""
        return dict(
            queue_document(
                result([]),
                {},
                FollowupQuery(history=history),
                parish_name="P",
                requested_at=SUBMITTED,
                zone=CHICAGO,
            ).metadata
        )

    assert "Request history" not in labels("current")
    note = labels("all")["Request history"]
    assert "not from when each version was submitted" in note


def test_the_worklist_view_exports_without_a_history_choice():
    """Export these requests posts the worklist's view, which has no history
    choice: the file is built (no AttributeError, which answered 500) and
    has no Request history note."""
    built = queue_document(
        result([]),
        {},
        WorklistQuery(),
        parish_name="P",
        requested_at=SUBMITTED,
        zone=CHICAGO,
    )
    assert "Request history" not in dict(built.metadata)


def test_two_new_members_with_one_name_are_numbered():
    """Rows stay distinct in every format, as the retired lists' did."""
    rows = [
        row(JOIN, member_name="New, Kid", member_duid=None),
        row(PROPOSED, member_name="New, Kid", member_duid=None),
    ]
    contacts = {
        JOIN: join_details(proposed=True, proposed_id="p-2", member_duid=None),
        PROPOSED: join_details(proposed=True, proposed_id="p-1", member_duid=None),
    }
    built = queue_document(
        result(rows),
        contacts,
        FollowupQuery(),
        parish_name="P",
        requested_at=SUBMITTED,
        zone=CHICAGO,
    )
    assert [line[1] for line in built.rows] == ["New Member 2", "New Member 1"]


def test_only_a_staff_file_says_who_decided_last():
    """Last decision and Last decision at, by address, blank where nobody decided;
    a leader's file has no such column or card line, whatever it is given (#4322)."""
    actor = Actor(label="Pat Staff", email="staff@example.org")
    decisions = {BARE: (actor, CONTACTED, "Their note")}
    rows = [row(JOIN), row(BARE)]
    staff, lead = (
        requests_file(WorklistQuery(stage="all"), rows, decisions=decisions, **reader)
        for reader in ({"roster": True}, {"lean": True})
    )
    lines = [dict(zip(staff.headings, line, strict=True)) for line in staff.rows]
    assert [(line["Last decision"], line["Last decision at"]) for line in lines] == [
        ("", ""),
        ("staff@example.org", CONTACTED.astimezone(CHICAGO)),
    ]
    plain = requests_file(WorklistQuery(stage="all"), rows, lean=True)
    assert (lead.headings, lead.rows) == (plain.headings, plain.rows)
    assert "staff@example.org" not in str(lead)
    names = {name for line in lead.card_lines for name in line}
    assert names | {"Member", "Member DUID"} == set(lead.headings)


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_a_staff_file_names_the_request_added_in_place_of_an_ignored_one(
    monkeypatch, role
):
    """As the page does, also while its Stage lists only the ignored one; a leader's
    file stays as it was (#4322). One in History took no request's place."""
    ignored = {"placement": Placement(Stage.IGNORED, Decision.IGNORED)}
    ignored |= {"stage": "ignored", "stage_label": "Ignored", "now_matches": True}
    added = {"ministry_name": "Food pantry", "stage": "to_enter_by_hand"}
    rows = [
        row(JOIN, **ignored),
        row(LEAVE, added_in_place_of_id=JOIN, **added),
        row(BARE, **ignored),
        row(PROPOSED, added_in_place_of_id=BARE, **added | {"stage": "history"}),
    ]
    built = []

    def capture(*args, **options):
        """Keep the lines beside each Stage and stop the export there."""
        built.append(options["states"])
        assert all(each["late"] for each in args[0]["rows"])
        raise LookupError("stop here")

    patch = monkeypatch.setattr
    patch(ministry_followup_exports, "read_rows", lambda *args: result(rows))
    patch(ministry_followup_exports, "request_contacts", lambda *args: {})
    patch(ministry_followup_exports, "request_notes", lambda *args, **options: {})
    patch(ministry_followup_exports, "asked_again", lambda rows: {})
    patch(ministry_followup_exports, "family_keys", lambda rows: None)
    patch(ministry_worklist, "last_decisions", lambda rows, leader: {})
    stub_reads(monkeypatch, ministry_followup_exports)
    # Every request came after the close (#4329).
    late = {"late": True}
    patch(
        ministry_followup_exports,
        "mark_late",
        lambda campaign, rows: [each.update(late) for each in rows],
    )
    patch(ministry_followup_exports, "queue_document", capture)
    principal = Principal(uuid4(), frozenset({role}), frozenset({9}))
    query = WorklistQuery(stage="ignored")
    with pytest.raises(LookupError):
        ministry_followup_exports.export_body(
            uuid4(), query, principal, "csv", CHICAGO, {}
        )
    matches = "ParishSoft now matches the Family's answer."
    place = ["Added in its place: Join Food pantry."] if role == "staff" else []
    assert built == [{JOIN: [matches, *place], BARE: [matches]}]


def test_the_csv_is_exactly_the_table():
    """One header row, then one row a request, as every export's CSV."""
    output = io.BytesIO()
    render_information(document(), output, format="csv")
    lines = list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))
    assert lines[0] == list(document().headings) and len(lines) == 5
    # The submission time reads as in the other review files (#4386).
    at = lines[0].index("Submitted")
    assert {line[at] for line in lines[1:]} == {"2054-10-05 09:30:00-05:00"}


@pytest.mark.parametrize(
    "values",
    [
        {"format": "doc", "timezone": "UTC"},
        {"format": "csv", "timezone": "Mars/Base"},
        {"format": "csv", "timezone": "UTC", "assignee": "any"},
        {"format": "csv", "timezone": "UTC", "state": "lost"},
        # The Staff-only Status choice for Members no longer in ParishSoft
        # (#1217) is never exported (Administrator, 2026-10-13).
        {"format": "csv", "timezone": "UTC", "state": "not_in_parishsoft"},
        # An empty format is not a missing one.
        {"format": "", "timezone": "UTC"},
    ],
)
def test_the_form_grammar_is_closed(values):
    """Only the queue's own filters, a format and a zone are accepted."""
    with pytest.raises(ValueError):
        _choices(RequestFactory().post("/", values).POST)


def test_a_request_without_a_format_gives_xlsx():
    """As every other page download does (#3780)."""
    _query, fmt, _zone = _choices(RequestFactory().post("/", {"timezone": "UTC"}).POST)
    assert fmt == "xlsx"


def test_the_form_carries_the_worklist_view():
    """The page posts the worklist's Stage and filters (#1684); the Members
    choice for Members no longer in ParishSoft is never exported."""
    values = {"stage": "ignored", "search": "Pat", "kind": "join", "ministry": ""}
    values |= {"members": "current", "sort": "name"}
    post = RequestFactory().post("/", values | {"format": "csv", "timezone": "UTC"})
    query, fmt, _zone = _choices(post.POST)
    assert (query.stage, query.search, query.sort, fmt) == (
        "ignored",
        "Pat",
        "name",
        "csv",
    )
    gone = values | {"members": "gone", "format": "csv", "timezone": "UTC"}
    with pytest.raises(ValueError):
        _choices(RequestFactory().post("/", gone).POST)


def test_the_form_carries_the_queue_view():
    """The applied filters, search and sort make the file; page does not."""
    values = FollowupQuery(search="Pat", action="leave", state="any").form_values()
    post = (
        RequestFactory()
        .post("/", values | {"format": "xlsx", "timezone": "UTC", "page": "3"})
        .POST
    )
    query, fmt, zone = _choices(post)
    assert (query.search, query.action, query.state, query.page) == (
        "Pat",
        "leave",
        "any",
        1,
    )
    assert (fmt, zone.key) == ("xlsx", "UTC")


def test_a_query_string_is_refused(monkeypatch):
    """The export takes the queue's POSTed form only."""
    monkeypatch.setattr(ministry_followup_exports, "runtime", Mock())
    monkeypatch.setattr(ministry_followup_exports, "_principal", Mock())
    values = {"format": "csv", "timezone": "UTC"}
    request = RequestFactory().post("/?search=x", values)
    assert ministry_followup_exports.export(request, uuid4()).status_code == 400


def test_the_audit_keeps_scope_without_values():
    """Count, Ministry DUIDs and the contact projection pass the audit schema."""
    context = {
        "outcome": Outcome.SUCCEEDED,
        "count": 3,
        "ministry_duids": [9, 11],
        "ministry_operational": False,
    }
    safe = sanitize(ContextKind.ACTION, context)
    assert safe["ministry_duids"] == [9, 11] and safe["count"] == 3
    assert safe["ministry_operational"] is False
    assert Action.MINISTRY_FOLLOWUP_EXPORTED.value == "ministry_followup_exported"


def test_details_merge_the_report_and_the_packet(monkeypatch):
    """A join's details come from the report; a leave's email and phones
    from the packet, by request or, for an earlier version, by Member. A
    Ministry the report cannot read gives no details rather than failing."""
    earlier = str(uuid4())

    def page(campaign_id, query, principal, *, ministry_id, action, every):
        """The report's rows for one Ministry and kind."""
        assert every and query.history == "all" and query.state == "any"
        if ministry_id == 13:
            raise PermissionError("not in the report")
        base = {
            "entity_kind": "member",
            "proposed_id": None,
            "emails": [],
            "phones": {},
            "email_visibility": None,
            "phone_visibility": None,
        }
        rows = {
            "join": [
                base
                | {
                    "id": JOIN,
                    "member_duid": 1,
                    "gender": "Male",
                    "age": 30,
                    "address_lines": ["1 Street"],
                    "emails": ["a@example.org"],
                    "email_visibility": "available",
                    "phone_visibility": "not_published",
                }
            ],
            "leave": [
                base | {"id": LEAVE, "member_duid": 2, "current_role": "Chair"},
                base | {"id": earlier, "member_duid": 2, "current_role": "Chair"},
            ],
        }[action]
        return {"rows": rows, "metadata": {"report_date": "2054-10-05"}}

    packet = {"emails": ["b@example.org"], "phones": {}}
    monkeypatch.setattr(ministry_contacts, "ministry_page", page)
    monkeypatch.setattr(
        ministry_contacts,
        "packet_contacts",
        lambda campaign_id, principal, ministries: (
            {LEAVE: packet | {"email_visibility": "available"}},
            {(9, ("member", 2)): packet | {"email_visibility": "available"}},
        ),
    )
    requests = [
        {"id": JOIN, "ministry_duid": 9, "action": "join"},
        {"id": LEAVE, "ministry_duid": 9, "action": "leave"},
        {"id": earlier, "ministry_duid": 9, "action": "leave"},
        {"id": BARE, "ministry_duid": 13, "action": "join"},
    ]
    found = ministry_contacts.request_contacts(uuid4(), Mock(), requests)
    assert set(found) == {JOIN, LEAVE, earlier}
    assert found[JOIN]["emails"] == ["a@example.org"]
    assert found[JOIN]["phone_visibility"] == "not_published"
    assert found[LEAVE]["current_role"] == "Chair"
    assert found[LEAVE]["emails"] == found[earlier]["emails"] == ["b@example.org"]


def followup_page(**context):
    """The follow-up template rendered as its view does, from detached values."""
    query = FollowupQuery()
    if "item" not in context:
        # The worklist page (#1684), which holds the export.
        return ministry_page(**context)
    return render_to_string(
        "stewardship/ministry-followup.html",
        {
            "campaign_id": uuid4(),
            "metadata": {"name": "Renewal", "source_as_of": SUBMITTED},
            "query": query,
            "rows": [],
            "total": 0,
            "ministries": [],
            "states": {},
            "outcomes": {},
            "mutable": True,
            "form": {},
            "history": [],
            "export_fields": query.form_values(),
            "export_pdf_limit": 1000,
            # Ministry requests' totals (#1133), with no request.
            "totals": {"joining": 0, "leaving": 0, "requests": 0},
            "table": report_table(
                [],
                number=1,
                size=50,
                total=0,
                carry=[],
                sorting=SORTING,
                sort=query.sort,
                action="/queue",
            ),
        }
        | context,
    )


def item(**values):
    """A request page's request."""
    return {
        "id": JOIN,
        "member_name": "Example, Pat",
        "ministry_name": "Choir",
        "action": "join",
        "submitted_at": SUBMITTED,
        "state_label": "New",
        "outcome_label": "",
        "open": False,
        "latest": True,
    } | values


def contact_section(html):
    """The request page's Contact details section."""
    start = html.index('<section id="followup-contact"')
    return html[start : html.index("</section>", start)]


def test_the_queue_offers_export_these_requests():
    """The shared export row (#1679) carries the applied view, the source
    note (its toggletip) and the browser's zone, unasked."""
    html = followup_page(total=1)
    start = html.index('<form id="table-export"')
    section = html[start : html.index("</form>", start)]
    assert 'aria-label="Export these requests"' in section
    assert 'id="table-export" data-table-sync' in section
    assert '<input type="hidden" name="search" value="">' in section
    assert '<input type="hidden" name="stage" value="to_review">' in section
    # No sensitive-data banner (#1539); the source note stays as help.
    assert "Sensitive parish" not in section
    assert "trusted device" not in section
    assert "Ministry leaders receive the email and phones of each Member" in section
    assert 'name="browser_timezone" data-browser-zone' in section
    assert 'name="timezone"' not in section
    # No count line (R37); the PDF limit line is drawn hidden below the limit.
    assert 'id="followup-export-pdf-limit" data-table-sync hidden' in html
    assert "The file holds" not in html
    assert "Export XLSX" in section and "Export CSV" in section


@pytest.mark.parametrize("testing", [False, True])
def test_the_export_tip_says_what_a_file_gives_ministry_leaders(testing):
    """A leader's Testing file keeps published contacts only (#3151), and
    the tip beside the buttons says so, as the file's Contacts line does."""
    section = render_to_string(
        "stewardship/ministry-worklist-export.html",
        {"w": {"testing": testing}, "total": 1, "export_pdf_limit": 1000},
    )
    words = "These are Testing answers, so Ministry leaders receive only published"
    assert (words in section) is testing
    assert ("who asked to join or leave their Ministry" in section) is not testing


def test_a_join_request_page_shows_its_members_contact_details():
    """Email, phones, address, gender and age, with Not published kept; the
    email a mail link, through the shared contact component (#2398)."""
    section = contact_section(followup_page(item=item(), contact=join_details()))
    assert '<a href="mailto:pat@example.org">pat@example.org</a>' in section
    assert "<dt>Phones</dt><dd>Not published</dd>" in section
    assert "1 Example Street<br>Exampleton, IN 46000" in section
    assert "<dt>Gender</dt><dd>Female</dd>" in section
    assert "Current Ministry role" not in section
    assert "added this Member on the form" not in section


def test_a_leave_request_page_shows_the_role_and_the_published_contacts():
    """A leave shows the Member's current role, email and phones: each
    phone labelled by its kind and a call link (#2398)."""
    html = followup_page(item=item(action="leave"), contact=leave_details())
    section = contact_section(html)
    assert "<dt>Current Ministry role</dt><dd>Member</dd>" in section
    assert "<dt>Email</dt><dd>Not published</dd>" in section
    assert (
        '<span class="contact-line"><span class="contact-kind">Mobile:</span> '
        '<a href="tel:+13175550100"><span class="nowrap">+1 (317) 555-0100</span>'
        "</a></span>"
    ) in section
    assert "Gender" not in section and "Known primary Family address" not in section


def test_a_member_added_on_the_form_says_so():
    """Their details are what the Family entered."""
    contact = join_details(proposed=True, proposed_id="p-1", member_duid=None)
    section = contact_section(followup_page(item=item(), contact=contact))
    assert "added this Member on the form" in section


@pytest.mark.parametrize("action", ["join", "leave"])
def test_a_member_with_no_email_or_phone_says_so(action):
    """A Member the Family added with no email or phone: one muted line, "No
    email or phone given", in place of the Email and Phones entries, as the
    table and Review one at a time say it (#2414); the rest of the details
    stay."""
    details = join_details if action == "join" else leave_details
    contact = details(
        proposed=True,
        proposed_id="p-1",
        member_duid=None,
        email_visibility="available",
        emails=[],
        phone_visibility="available",
        phones={},
    )
    section = contact_section(followup_page(item=item(action=action), contact=contact))
    assert (
        '<p><span class="contact-line contact-none">No email or phone given'
        "</span></p><dl>"
    ) in section
    assert "<dt>Email</dt>" not in section and "<dt>Phones</dt>" not in section
    assert "Unavailable" not in section and "Not published" not in section
    kept = "Gender" if action == "join" else "Current Ministry role"
    assert f"<dt>{kept}</dt>" in section
    # Not published is a value the reader may not see, not a missing one.
    hidden = contact | {"email_visibility": "not_published"}
    section = contact_section(followup_page(item=item(action=action), contact=hidden))
    assert "No email or phone given" not in section
    assert "<dt>Email</dt><dd>Not published</dd>" in section


def test_an_unread_leave_keeps_its_unavailable_entries():
    """A leave whose email and phones could not be read (no visibility, the
    packet held none for it) keeps Email and Phones Unavailable, never "No
    email or phone given" (#2414)."""
    contact = leave_details(
        email_visibility=None, emails=[], phone_visibility=None, phones={}
    )
    section = contact_section(followup_page(item=item(action="leave"), contact=contact))
    assert "<dt>Email</dt><dd>Unavailable</dd>" in section
    assert "<dt>Phones</dt><dd>Unavailable</dd>" in section
    assert "No email or phone given" not in section


def test_no_details_say_so():
    """A request whose details cannot be read says so plainly."""
    section = contact_section(followup_page(item=item(), contact=None))
    assert "No contact details are available for this request." in section


def export_buttons(html):
    """The export row's buttons, the data-table-sync node each view redraws."""
    start = html.index('id="followup-export-buttons"')
    return html[start : html.index("</span>", start)]


def test_the_pdf_is_offered_only_up_to_its_limit():
    """Above the limit Export PDF is unavailable, and the line below the row
    says why; CSV and XLSX stay offered. The row and the line are redrawn with
    each applied view."""
    html = followup_page(total=3, export_pdf_limit=2)
    buttons = export_buttons(html)
    assert 'value="pdf" disabled data-server-disabled' in buttons
    assert 'value="csv" aria-describedby' in buttons
    assert 'id="followup-export-buttons" data-table-sync' in html
    assert "Export PDF is limited to 2 requests" in html
    assert 'id="followup-export-pdf-limit" data-table-sync>' in html
    html = followup_page(total=2, export_pdf_limit=2)
    assert "disabled" not in export_buttons(html)
    assert "The PDF is limited" not in html


def test_a_pdf_above_the_limit_is_refused_before_contacts_are_read(monkeypatch):
    """A stale page or hand-made form asking for too large a PDF gets the
    typed refusal, and no contact detail is read for it; CSV is not limited."""
    rows = [row(str(uuid4())) for _ in range(3)]
    reads = []
    patch = monkeypatch.setattr
    patch(ministry_followup_exports, "EXPORT_PDF_LIMIT", 2)
    patch(ministry_followup_exports, "runtime", Mock())
    patch(ministry_followup_exports, "_principal", Mock())
    patch(ministry_followup_exports, "admit_report_read", Mock())
    patch(ministry_followup_exports, "_audit", Mock())
    patch(ministry_followup_exports, "counted_now", ResponseScope)
    patch(ministry_followup_exports, "followup_page", lambda *a, **k: result(rows))
    patch(ministry_followup_exports, "place", lambda found, principal: found)
    patch(
        ministry_followup_exports,
        "request_contacts",
        lambda *args: reads.append(args) or {},
    )
    patch(
        ministry_followup_exports,
        "campaign_response",
        lambda request, campaigns, **options: (options["open_content"](), Mock())[1],
    )
    values = FollowupQuery().form_values() | {"format": "pdf", "timezone": "UTC"}
    response = ministry_followup_exports.export(
        RequestFactory().post("/", values), uuid4()
    )
    assert response.status_code == 400 and not reads
    assert str(response.stewardship_refusal.message) == (
        "The PDF is limited to 2 requests."
    )
    assert "CSV or XLSX" in str(response.stewardship_refusal.fix)


def test_the_file_reads_the_queues_own_selection(monkeypatch):
    """The rows are the queue's whole selection with its default presence.

    Members no longer in ParishSoft must stay out of the file (Administrator,
    2026-10-13). The queue's selection leaves them out by default (#1217), so
    the export must read it exactly as the queue does: never with
    ``every_member``, which only the roster rows use to list them.
    """
    calls = []

    def selection(campaign_id, query, principal, **options):
        """Record the read, then end the export (nothing else is under test)."""
        calls.append((query, options))
        raise PermissionError("stop here")

    patch = monkeypatch.setattr
    patch(ministry_followup_exports, "runtime", Mock())
    patch(ministry_followup_exports, "_principal", Mock())
    patch(ministry_followup_exports, "admit_report_read", Mock())
    patch(ministry_followup_exports, "_audit", Mock())
    patch(ministry_followup_exports, "counted_now", ResponseScope)
    patch(ministry_followup_exports, "followup_page", selection)
    patch(
        ministry_followup_exports,
        "campaign_response",
        lambda request, campaigns, **options: (options["open_content"](), Mock())[1],
    )
    values = FollowupQuery(action="join").form_values() | {
        "format": "csv",
        "timezone": "UTC",
    }
    ministry_followup_exports.export(RequestFactory().post("/", values), uuid4())
    assert calls == [(FollowupQuery(action="join"), {"whole": True})]


def test_the_ministry_to_enter_comes_first(monkeypatch):
    """Whoever types from a file enters the Ministry in force: an Edit's, not the one
    the Family chose, which stays beside it (#4277). With nothing to enter it is
    blank, and the PDF's card, which else opens with it, has no such line."""
    built = document(roster=True)
    lines = [dict(zip(built.headings, line, strict=True)) for line in built.rows]
    assert [(line["Ministry to enter"], line["Ministry"]) for line in lines] == [
        ("", "Choir"),
        ("", "Choir"),
        ("Food pantry", "Choir"),
        ("", "Choir"),
    ]
    cards = list(information_records(built))[1:]
    # The writer draws no line for a blank.
    assert [next(filter(lambda pair: pair[1], card.fields)) for card in cards] == [
        ("Request", "Join"),
        ("Request", "Leave (cannot participate)"),
        ("Ministry to enter", "Food pantry"),
        ("Request", "Join"),
    ]
    ordered = [name for line in CARD_LINES for name in line]
    assert sorted((*ordered, "Member", "Member DUID")) == sorted(HEADINGS)


@pytest.mark.parametrize(
    ("stage", "flags", "expected"),
    [
        (Stage.TO_ENTER_BY_HAND, {}, "Choir"),
        (Stage.TO_ENTER_BY_HAND, {"already_held": True}, ""),
        (Stage.ENTERED_BY_HAND, {}, ""),
        (Stage.ENTERED_BY_HAND, {"not_seen": True}, "Choir"),
        (Stage.CONFIRMED, {}, ""),
        (Stage.HISTORY, {}, ""),
    ],
)
def test_the_ministry_to_enter_is_only_what_is_still_to_type(stage, flags, expected):
    """A name reads as an order, so none stands where ParishSoft has it already."""
    given = row(JOIN, placement=Placement(stage), stage_label=stage.label, **flags)
    assert ministry_followup_exports.ministry_to_enter(given) == expected


@pytest.mark.parametrize(
    ("values", "asked", "words"),
    [
        ({}, None, []),
        ({"in_campaign": True}, None, []),
        ({"already_held": True}, None, ["ParishSoft already holds this value."]),
        (
            {"now_matches": True},
            None,
            ["ParishSoft now matches the Family's answer."],
        ),
        (
            {"ends": (date(2055, 12, 31), False)},
            None,
            ["Ends on Dec 31, 2055 in ParishSoft."],
        ),
        (
            {"ends": (date(2055, 6, 30), True)},
            None,
            [
                "Ends on Jun 30, 2055 in ParishSoft, before the commitment period "
                "does. Enter a later end date there."
            ],
        ),
        ({"ends": None}, None, []),
        ({}, (None, CONTACTED, False), ["Family unticked Oct 7."]),
        (
            {"action": "leave"},
            (None, CONTACTED, False),
            ["Family chose to continue Oct 7."],
        ),
        ({}, (None, CONTACTED, True), ["Family removed this New Member Oct 7."]),
        ({}, (CONTACTED, None, False), ["Family asked again Oct 7."]),
        # The Family's Ministry is the one removed, not the one of the Edit.
        (
            {"in_campaign": False, "reviewed_ministry_name": "Food pantry"},
            None,
            ["Removed from this campaign: Choir."],
        ),
        # The page says nothing else of a request in History.
        (
            {"state": "cancelled", "already_held": True, "in_campaign": False},
            (None, CONTACTED, False),
            ["Removed from this campaign: Choir."],
        ),
    ],
)
def test_the_lines_beside_a_stage(values, asked, words):
    """What the page says of a request's state goes into a file too (#4277)."""
    lines = state_lines(row(JOIN, **values), asked, lambda when: f"Oct {when.day}")
    assert lines == words


def requests_file(query, rows, **options):
    """A Staff file of ``rows`` for ``query``, whose Ministries have names."""
    found = result(rows) | {"ministries": [{"duid": 9, "name": "Food pantry"}]}
    return queue_document(
        found,
        {},
        query,
        parish_name="P",
        requested_at=SUBMITTED,
        zone=CHICAGO,
        **options,
    )


def test_the_stage_cell_holds_the_lines_and_the_flag():
    """In the Stage's own cell, so that no column is new; a bare one stays bare."""
    entered = {
        "placement": Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED),
        "stage_label": "Entered by hand",
        "not_seen": True,
    }
    rows = [row(JOIN), row(BARE), row(LEAVE, **entered)]
    states = {BARE: ["ParishSoft already holds this value.", "Family unticked Oct 7."]}
    built = requests_file(WorklistQuery(stage="all"), rows, states=states)
    at = HEADINGS.index("Stage")
    assert [line[at] for line in built.rows] == [
        "To review",
        "To review. ParishSoft already holds this value. Family unticked Oct 7.",
        "Entered by hand, Not seen in ParishSoft",
    ]


def test_a_late_request_says_so_last_in_its_stage():
    """As its page's chip and every other file with a Submitted column (#4329)."""
    states = {JOIN: ["ParishSoft already holds this value."]}
    built = requests_file(
        WorklistQuery(stage="all"), [row(JOIN, late=True), row(BARE)], states=states
    )
    at = HEADINGS.index("Stage")
    assert [line[at] for line in built.rows] == [
        "To review. ParishSoft already holds this value. "
        "Late: after the campaign closed.",
        "To review",
    ]


@pytest.mark.parametrize(
    ("values", "words"),
    [
        (
            {"stage": "to_enter_by_hand", "ministry": "9"},
            "Stage: To enter by hand. Ministry: Food pantry.",
        ),
        ({"stage": "all"}, "Stage: Every stage. Ministry: Every Ministry."),
        (
            {"stage": "not_seen", "kind": "join"},
            f"Stage: Not seen in ParishSoft. Ministry: Every Ministry. {NARROWED}",
        ),
        (
            {"stage": "history", "search": "Sample"},
            f"Stage: History. Ministry: Every Ministry. {NARROWED}",
        ),
        # One that no list names keeps what identifies it.
        (
            {"stage": "to_review", "ministry": "12"},
            "Stage: To review. Ministry: DUID 12.",
        ),
    ],
)
def test_a_file_says_which_part_of_the_list_it_is(monkeypatch, values, words):
    """The Stage and the Ministry's name, on every page of the PDF and on the XLSX's
    information sheet, never the search text (#4277)."""
    built = requests_file(WorklistQuery(**values), [row(JOIN)] * 7)
    drawn, draw = [], pdf_design.Canvas.text

    def keep(canvas, x, y, value, *args, **kwargs):
        """Note each text drawn, then draw it."""
        drawn.append(str(value))
        return draw(canvas, x, y, value, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", keep)
    render_information(built, io.BytesIO(), format="pdf")
    pages = sum(text.startswith("Page ") for text in drawn)
    assert pages > 1 and drawn.count(words) == pages
    output = io.BytesIO()
    render_information(built, output, format="xlsx")
    sheet = load_workbook(io.BytesIO(output.getvalue()))["Report information"]
    assert dict(sheet.iter_rows(values_only=True))["Filters"] == words
    assert "Sample" not in str(built)
