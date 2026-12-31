"""Limitations report shaping and exports (#247 follow-up, #970).

The report was "Talents and limitations"; since #970 it lists only the
limitations, and its SQL (``stewardship_limitations_report_v3`` since #3151)
neither lists nor counts older answers' stored talents. Since #1685 the page
is the cannot-participate stream's review worklist, and each download row
carries its Stage.
"""

import copy
import csv
import io
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.reports import (
    limitation_worklist,
    limitations,
    pdf_design,
)
from parishkit.stewardship.reports.limitation_worklist import (
    answer_rows,
    worklist_rows,
)
from parishkit.stewardship.reports.limitations import (
    FAMILY_CAPTION,
    FAMILY_GIVE_CAPTION,
    MEMBER_CAPTION,
    PRIVACY,
    LimitationsQuery,
    limitations_csv,
    limitations_pdf,
    limitations_xlsx,
    shape_result,
)
from parishkit.stewardship.responses.service import DEFAULT_TALENTS

PAINTER = DEFAULT_TALENTS[0].id
WHEN = "2026-10-05T14:00:00+00:00"
# ParishSoft status follows each Family name (#1216).
MEMBER_HEADINGS = [
    "Member",
    "Member DUID",
    "Family",
    "ParishSoft status",
    "Family DUID",
    "Phones",
    "Emails",
    "Cannot participate in Ministries",
    "Submitted",
    "Stage",
    "Last decision",
    "Last decision at",
    "Note",
]
FAMILY_HEADINGS = [
    "Family",
    "ParishSoft status",
    "Family DUID",
    "Phones",
    "Emails",
    "Limitation",
    "Submitted",
    "Stage",
    "Last decision",
    "Last decision at",
    "Note",
]
# The Family's contact details, as ``add_contacts`` gives them (#4386).
PHONES = "Alex Example (Mobile): +1 (555) 555-0100"
EMAILS = "Family record: home@example.org\nAlex Example: alex@example.org"
# The writers read ``zone.key``, so tests pass a ZoneInfo, as the view does.
UTC_ZONE = ZoneInfo("UTC")
# The download context the view lends the XLSX and PDF writers.
CONTEXT = dict(
    parish="Example Parish",
    campaign="Stewardship 2055",
    as_of=datetime.fromisoformat(WHEN),
)


@pytest.fixture(autouse=True)
def no_user_rows(monkeypatch):
    """No database here: no address is a current user, so every reviewer
    keeps the address the rows carry (#2259; the PostgreSQL tests read the
    Names)."""
    monkeypatch.setattr(limitation_worklist, "address_actors", lambda addresses: {})


def workbook(shaped, zone=UTC_ZONE):
    """The XLSX download of ``shaped``, opened."""
    return load_workbook(io.BytesIO(limitations_xlsx(shaped, zone, **CONTEXT)))


def result():
    """A raw SQL projection with one Member and one Family."""
    return {
        "members": [
            {
                "family_name": "Example",
                "family_duid": 10,
                "phones": PHONES,
                "emails": EMAILS,
                "member_name": "Alex Example",
                "member_duid": 3,
                "proposed": False,
                "cannot_serve": True,
                "submitted_at": WHEN,
                "kind": "member",
                "member_key": "3",
                "version": 0,
                "decision": None,
                "in_force": False,
                "decided_by": None,
                "decided_at": None,
                "note": None,
            }
        ],
        "families": [
            {
                "family_name": "Example",
                "family_duid": 10,
                "phones": PHONES,
                "emails": EMAILS,
                "submitted_at": WHEN,
                "kind": "family",
                "member_key": "",
                "version": 1,
                "decision": "accepted",
                "in_force": True,
                "decided_by": "staff@example.org",
                "decided_at": WHEN,
                "note": "",
            }
        ],
        "summary": {"cannot_serve": 1, "cannot_attend": 1},
    }


def test_shaping_parses_response_times_and_keeps_the_summary():
    """The SQL rows pass through with parsed times; the summary is as read."""
    shaped = shape_result(result())
    assert shaped["members"][0]["submitted_at"].isoformat() == WHEN
    assert shaped["families"][0]["submitted_at"].isoformat() == WHEN
    assert shaped["summary"] == {"cannot_serve": 1, "cannot_attend": 1}


def test_a_family_no_longer_in_parishsoft_has_a_blank_name_and_its_status():
    """The download splits the page's badge out of the name cell (#1216)."""
    raw = result()
    raw["members"][0]["family_name"] = None
    raw["families"][0]["family_name"] = None
    rows = list(
        csv.reader(
            io.StringIO(limitations_csv(shape_result(raw), UTC).decode("utf-8-sig"))
        )
    )
    assert rows[1][2:4] == ["", "Not in ParishSoft"]
    assert rows[4][:2] == ["", "Not in ParishSoft"]


def test_downloads_match_the_page_columns():
    """CSV and XLSX hold the page's columns in its order (#932, #970).

    A proposed Member has no DUID yet, so its Member DUID cell is empty.
    """
    raw = result()
    raw["members"].append(
        raw["members"][0]
        | {"member_name": "New Example", "member_duid": None, "proposed": True}
    )
    shaped = shape_result(raw)
    rows = list(
        csv.reader(io.StringIO(limitations_csv(shaped, UTC).decode("utf-8-sig")))
    )
    assert rows[0] == MEMBER_HEADINGS
    member = ["Alex Example", "3", "Example", "", "10", PHONES, EMAILS]
    member += ["Yes", WHEN, "To review", "", "", ""]
    assert rows[1] == member
    assert rows[2] == ["New Example (proposed)", "", *member[2:]]
    rows.pop(2)
    assert rows[2] == [] and rows[3] == FAMILY_HEADINGS
    # The Family's answer was accepted, and its decision still holds.
    assert rows[4] == [
        "Example",
        "",
        "10",
        PHONES,
        EMAILS,
        "Cannot attend Mass or prayer services",
        WHEN,
        "To handle. Accepted.",
        "staff@example.org",
        WHEN,
        "",
    ]
    book = workbook(shaped)
    assert [cell.value for cell in book["Members"][1]] == MEMBER_HEADINGS
    assert [cell.value for cell in book["Families"][1]] == FAMILY_HEADINGS


def test_every_file_has_the_notes_that_the_page_shows(monkeypatch):
    """The note of a decision that is in force, and no other (#4244): a note on
    an answer that the Family changed since is on neither. A formula stays
    text, and a PDF row with the longest note there can be is drawn whole."""
    raw = result()
    raw["members"][0] |= {"note": "Of an earlier answer", "decision": "ignored"}
    raw["families"][0]["note"] = "=1+1 " + "Called twice. " * 142
    shaped = shape_result(raw)
    shown = {row["kind"]: row["note"] for row in worklist_rows(answer_rows(shaped))}
    assert shown == {"member": "", "family": raw["families"][0]["note"]}
    text = limitations_csv(shaped, UTC).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert (rows[1][-1], rows[4][-1]) == ("", "'" + shown["family"])
    book = workbook(shaped)
    assert book["Members"]["M2"].value in (None, "")
    note = book["Families"]["K2"]
    assert note.data_type == "s" and note.value == shown["family"]
    assert note.alignment.wrap_text
    _, drawn, _ = captured_pdf(monkeypatch, shaped)
    (card,), _ = drawn[1]
    lines = pdf_design.record_body(card)
    first = [line.label for line in lines].index("Note")
    note = " ".join(line.text for line in lines[first:])
    assert note.split() == shown["family"].split()


def test_the_files_say_who_decided_and_that_an_answer_is_an_earlier_one():
    """Last decision and Last decision at while the decision holds, and the
    page's words under the stage of an earlier response's answer (#4322)."""
    raw = result()
    raw["members"][0] |= {"earlier": True, "decision": "ignored"}
    raw["members"][0] |= {"decided_by": "past@example.org", "decided_at": WHEN}
    shaped = shape_result(raw)
    # Pledges' answers carry an actor, whose files give the address.
    actor = Actor(label="Pat Staff", email="pat@example.org")
    shaped["contributions"] = [
        shaped["families"][0] | {"kind": "cannot_give", "decided_by": actor}
    ]
    ((member,), (attend, give)) = limitations.export_tables(shaped, UTC)
    assert member[9:] == ("To review. From an earlier response.", "", "", "")
    assert attend[7:] == ("To handle. Accepted.", "staff@example.org", WHEN, "")
    assert give[8:10] == ("pat@example.org", WHEN)
    # Both lines, in the page's order.
    shaped["families"][0]["earlier"] = True
    _, (both, _) = limitations.export_tables(shaped, UTC)
    assert both[7] == "To handle. Accepted. From an earlier response."
    # The page's row says the same.
    (shown,) = worklist_rows([shaped["members"][0] | {"id": "m"}])
    assert shown["stage_note"] == limitations.EARLIER
    assert (shown["decided_by"], shown["decided_at"]) == ("", None)
    sheet = workbook(shaped)["Families"]
    assert sheet["J2"].is_date and sheet["J2"].value == datetime(2026, 10, 5, 14)


def test_the_files_say_which_answers_are_late():
    """In the Stage of both tables, after the page's own words (#4329)."""
    shaped = shape_result(result())
    ((plain,), (accepted,)) = limitations.export_tables(shaped, UTC)
    for row in shaped["members"] + shaped["families"]:
        row["late"] = True
    ((member,), (family,)) = limitations.export_tables(shaped, UTC)
    assert member[9] == "To review. Late: after the campaign closed."
    assert family[7] == "To handle. Accepted. Late: after the campaign closed."
    assert (plain[9], accepted[7]) == ("To review", "To handle. Accepted.")
    assert member[:9] == plain[:9] and family[:7] == accepted[:7]


def test_pdf_prints_both_tables_as_cards_with_the_csv_columns_and_rows(monkeypatch):
    """The PDF (#966) is the CSV's two tables, Members then Families, a card for
    each row (#4386).

    A card has its CSV row's headings and values, only the times worded in the
    parish's date format; the Families' start on their own page, and one frame
    names the parish, campaign and both counts.
    """
    zone = ZoneInfo("America/Chicago")
    raw = result()
    raw["members"][0]["member_name"] = "=cmd"
    shaped = shape_result(raw)
    body, drawn, _ = captured_pdf(monkeypatch, shaped)
    # Two pages: the Families do not share the Members' page.
    assert body.startswith(b"%PDF-") and b"/Count 2" in body
    csv_rows = list(
        csv.reader(io.StringIO(limitations_csv(shaped, zone).decode("utf-8-sig")))
    )
    assert csv_rows[0] == MEMBER_HEADINGS and csv_rows[3] == FAMILY_HEADINGS
    ((member,), frame), ((family,), _) = drawn
    # The formula-like name prints as typed; the CSV guards it.
    assert (member.title, family.title) == ("=cmd (DUID 3)", "Example (DUID 10)")
    # What the title holds, then every other column: the Family's contact first.
    assert {name for name, _ in member.fields} == {*MEMBER_HEADINGS[2:]}
    assert {name for name, _ in family.fields} == {FAMILY_HEADINGS[1]} | {
        *FAMILY_HEADINGS[3:]
    }
    filled = [name for name, value in member.fields if value]
    assert filled[:4] == ["Family", "Family DUID", "Phones", "Emails"]
    assert filled[4:] == ["Cannot participate in Ministries", "Submitted", "Stage"]
    member, family = dict(member.fields), dict(family.fields)
    assert member["Submitted"] == family["Submitted"] == "Oct 5, 2026 9:00 AM"
    assert (member["Phones"], family["Emails"]) == (PHONES, EMAILS)
    assert family["Limitation"] == "Cannot attend Mass or prayer services"
    assert frame.eyebrow == "Example Parish · Stewardship 2055"
    # The cards' frame adds two blank lines of room for their captions.
    assert frame.details == (
        "1 Member cannot participate in Ministries; 1 Family cannot attend Mass.",
        "",
        "",
    )


def test_a_card_without_contact_details_has_no_line_for_them(monkeypatch):
    """A Family that ParishSoft no longer has, or one with neither."""
    raw = result()
    raw["families"][0] |= {"phones": "", "emails": "", "family_name": None}
    _, drawn, _ = captured_pdf(monkeypatch, shape_result(raw))
    (card,), _ = drawn[1]
    assert card.title == "DUID 10"
    labels = {line.label for line in pdf_design.record_body(card)}
    assert "ParishSoft status" in labels and not {"Phones", "Emails"} & labels


def test_xlsx_report_information_states_what_the_pdf_frame_states():
    """The workbook's "Report information" sheet (#926) names the download.

    Like the other reports' workbooks, it states the parish, campaign,
    download time in the chosen zone, both counts and the privacy line the
    PDF's page frame shows; the CSV stays the two tables alone.
    """
    zone = ZoneInfo("America/Chicago")
    book = workbook(shape_result(result()), zone)
    assert book.sheetnames == ["Members", "Families", "Report information"]
    sheet = book["Report information"]
    rows = list(sheet.iter_rows(values_only=True))
    assert rows == [
        ("Report", "Limitations"),
        ("Parish", "Example Parish"),
        ("Campaign", "Stewardship 2055"),
        # A native date-time cell, in the download's zone (9 AM Chicago).
        ("Downloaded at", datetime(2026, 10, 5, 9, 0)),
        ("Display time zone", "America/Chicago"),
        ("Members in this file", "1"),
        ("Family rows in this file", "1"),
        ("Privacy", PRIVACY),
    ]
    assert sheet["B4"].is_date
    assert sheet["A1"].font.b and sheet.page_setup.orientation == "portrait"
    assert book.properties.title == "Limitations"
    assert book.properties.created == datetime(2026, 10, 5, 14, 0)


def test_exports_keep_formula_text_literal():
    """A parish-typed name such as =cmd is never a spreadsheet formula."""
    shaped = shape_result(result())
    shaped["members"][0]["member_name"] = "=cmd"
    rows = list(
        csv.reader(io.StringIO(limitations_csv(shaped, UTC).decode("utf-8-sig")))
    )
    assert rows[1][0] == "'=cmd"
    book = workbook(shaped)
    value = book["Members"]["A2"]
    assert value.data_type == "s" and value.value == "=cmd"


def test_xlsx_escapes_control_characters_in_source_names():
    """A vertical tab pasted into a ParishSoft name cannot break the workbook.

    openpyxl rejects characters XML 1.0 forbids, so a raw write raised and the
    download failed. The shared writer escapes them reversibly instead.
    """
    raw = result()
    raw["members"][0]["member_name"] = "Alex\x0bExample"
    raw["families"][0]["family_name"] = "Example\x0b"
    shaped = shape_result(raw)
    book = workbook(shaped)
    member = book["Members"]["A2"]
    assert member.data_type == "s" and member.value == "Alex\\u000bExample"
    assert book["Families"]["A2"].value == "Example\\u000b"


def page(raw, paging=None, stage="all"):
    """Render the worklist page from a shaped result, as the view does."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.reports.limitation_worklist import (
        SORTING,
        WorklistQuery,
        answer_rows,
        at_stage,
        worklist_page,
    )
    from parishkit.stewardship.web.tables import paginate

    shaped = shape_result(raw)
    query = WorklistQuery(stage=stage)
    shown, counts = at_stage(answer_rows(shaped), stage)
    table = paginate(shown, paging or {}, sorting=SORTING)
    worklist, table = worklist_page(counts, query, table, "/report", mutable=True)
    return render_to_string(
        "stewardship/limitations-report.html",
        {
            "worklist": worklist,
            "table": table,
            "campaign_id": "00000000-0000-4000-8000-000000000000",
            "query": query,
            "query_fields": query.form_values(),
            "mutable": True,
        },
    )


def test_report_page_is_named_limitations_and_never_shows_talents():
    """The page is "Limitations", with no talent column, count or filter."""
    html = page(result())
    assert "<h1>Limitations</h1>" in html
    assert "talent" not in html.casefold()
    assert '<select id="limitations-filter" name="show">' in html
    assert '<option value="cannot_serve"' in html
    assert '<option value="cannot_attend"' in html


def test_the_show_filter_takes_only_the_limitation_words():
    """The Show filter is closed, and the SQL takes the same parameters."""
    for word in ("any", "cannot_serve", "cannot_attend"):
        query = LimitationsQuery.parse({"search": "Alex", "show": word})
        assert query.form_values() == {"search": "Alex", "show": word}
    # A talent's id (the filter's old values) and the old field name are
    # refused, as any other unknown filter is.
    for invalid in ({"show": PAINTER}, {"talent": "any"}, {"show": "talents"}):
        with pytest.raises(ValueError):
            LimitationsQuery.parse(invalid)


def table_body(raw, paging):
    """The rendered worklist table of the page (shaping a copy of ``raw``)."""
    html = page(copy.deepcopy(raw), paging)
    return html[html.index("<table") : html.index("</table>")]


def duid(heading, value):
    """A name cell's DUID line (#2124): muted, under the name, its heading
    hidden but read."""
    return (
        '<span class="stack-line cell-detail nowrap"><span class="visually-hidden">'
        f"{heading} </span>{value}</span>"
    )


def test_the_table_leads_with_the_family_then_the_member_and_their_duids():
    """Family, Family DUID, Member, Member DUID, then the shared columns
    (#932, #1685); each DUID sits on the line under its name and sorts
    (#2124)."""
    raw = result()
    raw["members"].append(
        raw["members"][0]
        | {"family_name": "Other", "family_duid": 7, "member_name": "B"}
        | {"member_duid": 41, "member_key": "41"}
    )
    table = table_body(raw, {"sort": "duid"})
    columns = ["family", "duid", "member", "member_duid"]
    positions = [table.index(f'data-sort-column="{key}"') for key in columns]
    assert positions == sorted(positions)
    assert 'data-sort-column="talents"' not in table
    family_10 = duid("Family DUID", 10) + '</th><td class="name-cell"'
    # The name wraps to two lines, then clamps, whole in its tip (#2124).
    clamp = '<span class="cell-clamp name-clamp" data-clip-tip>'
    assert family_10 + ' data-label="Member">' + clamp + "Alex Example" in table
    assert "Alex Example</span>" + duid("Member DUID", 3) + "</td>" in table
    assert "Cannot participate in any Ministries" in table
    assert "Cannot attend Mass or prayer services" in table
    # Sorted by Family DUID: 7 comes before 10.
    assert table.index(duid("Family DUID", 7)) < table.index(duid("Family DUID", 10))
    # Sorted by Member DUID, descending: 41 comes before 3.
    table = table_body(raw, {"sort": "-member_duid"})
    assert table.index(duid("Member DUID", 41)) < table.index(duid("Member DUID", 3))


def test_a_proposed_member_reads_new_member_and_sorts_last():
    """A proposed Member has no DUID; its cell reads New Member and sorts
    after the Members' DUIDs."""
    raw = result()
    raw["members"].append(
        raw["members"][0]
        | {"member_name": "New", "member_duid": None, "proposed": True}
        | {"kind": "proposed_member", "member_key": str(UUID(int=5))}
    )
    table = table_body(raw, {"sort": "member_duid"})
    assert "New</span>" + duid("Member DUID", "New Member") + "</td>" in table
    assert table.index(duid("Member DUID", 3)) < table.index("New Member")


def test_each_familys_members_are_in_household_order(monkeypatch):
    """#3259: the page, its files and the wizard list heads first; the
    Families keep the order the selection gives them."""
    types = {"3": ("Child", "2015-01-01"), "8": ("Wife", None), "9": ("Head", None)}
    monkeypatch.setattr(limitations, "member_types", lambda source, duids: types)
    row = result()["members"][0]
    added = {"kind": "proposed_member", "member_duid": None}
    rows = [
        row | {"family_duid": 20, "member_key": "8"},
        row | added | {"member_key": str(UUID(int=5))},
        row | {"member_key": "3"},
        row | {"member_key": "8"},
        row | {"member_key": "9"},
    ]
    limitations.order_members("source", rows)
    assert [(each["family_duid"], each["member_key"]) for each in rows] == [
        (20, "8"),
        (10, "9"),
        (10, "8"),
        (10, "3"),
        (10, str(UUID(int=5))),
    ]


def test_the_stage_filter_lists_and_counts_each_stage():
    """The Family's accepted answer is To handle; the Member's is To review."""
    html = page(result(), stage="to_review")
    assert ">To review (1)</option>" in html and ">To handle (1)</option>" in html
    assert ">Every stage (2)</option>" in html
    table = html[html.index("<table") : html.index("</table>")]
    assert "Alex Example" in table and "To handle" not in table


def captured_pdf(monkeypatch, shaped):
    """Render the PDF; return its body, each part's cards and drawn captions."""
    drawn, captions, original = [], [], pdf_design.record_pages

    def capture(cards, frame):
        """Keep each part's cards, then lay them out."""
        cards = list(cards)
        drawn.append((cards, frame))
        return original(cards, frame)

    text = pdf_design.Canvas.text

    def keep_caption(canvas, x, y, value, size, face="regular", *args, **kwargs):
        """Note each caption drawn, then draw the text."""
        if value in (MEMBER_CAPTION, FAMILY_CAPTION, FAMILY_GIVE_CAPTION):
            captions.append((value, y))
        return text(canvas, x, y, value, size, face, *args, **kwargs)

    monkeypatch.setattr(pdf_design, "record_pages", capture)
    monkeypatch.setattr(pdf_design.Canvas, "text", keep_caption)
    body = limitations_pdf(
        shaped,
        ZoneInfo("America/Chicago"),
        parish="Example Parish",
        campaign="Stewardship 2055",
        as_of=datetime.fromisoformat(WHEN),
    )
    return body, drawn, captions


def test_pdf_names_each_table_by_what_it_lists(monkeypatch):
    """Every PDF page has its part's heading, clear of the cards."""
    _, drawn, captions = captured_pdf(monkeypatch, shape_result(result()))
    assert [caption for caption, _ in captions] == [MEMBER_CAPTION, FAMILY_CAPTION]
    # Each caption sits in the room the tables leave below the header rule
    # (two detail lines), above the first card.
    (_, body), _ = drawn
    room = body.body_top - 2 * pdf_design.SMALL_PITCH
    assert all(room < y < body.body_top for _, y in captions)


def test_pdf_with_no_families_still_prints_both_tables(monkeypatch):
    """No Family who cannot attend: the Families page says no rows match.

    The Families table still gets its own captioned page, so the file says
    plainly that the list is empty rather than leaving it out.
    """
    raw = result()
    raw["families"] = []
    raw["summary"]["cannot_attend"] = 0
    body, drawn, captions = captured_pdf(monkeypatch, shape_result(raw))
    assert body.startswith(b"%PDF-") and b"/Count 2" in body
    (members, frame), (families, _) = drawn
    assert len(members) == 1 and families == []
    assert [caption for caption, _ in captions] == [MEMBER_CAPTION, FAMILY_CAPTION]
    assert frame.details[0].endswith("0 Families cannot attend Mass.")


def with_contribution(stage="to_enter_by_hand"):
    """The shaped report plus one Family that cannot contribute financially
    (R39 finding 11), at Pledges ``stage``, as ``cannot_contribute`` reads it."""
    from parishkit.stewardship.pipeline import Placement, Stage

    shaped = shape_result(result())
    shaped["contributions"] = [
        {
            "kind": "cannot_give",
            "member_key": "",
            "family_name": "Example",
            "family_duid": 10,
            "submitted_at": datetime.fromisoformat(WHEN),
            "pledge_item": str(UUID(int=5)),
            "version": 1,
            "placement": Placement(Stage(stage)),
            "in_force": True,
            "decided_by": "",
            "decided_at": None,
            "note": "",
            "pledges_url": f"/admin/reports/financial/pledges/?stage={stage}",
        }
    ]
    return shaped


def test_cannot_contribute_rows_follow_the_families_in_every_file():
    """CSV and XLSX list the Cannot contribute row after the Families'
    answers, with its Limitation and Pledges stage; the files count Family
    rows, and the PDF frame counts each kind on its own."""
    from parishkit.stewardship.reports.limitations import row_count, summary_line

    shaped = with_contribution()
    rows = list(
        csv.reader(io.StringIO(limitations_csv(shaped, UTC).decode("utf-8-sig")))
    )
    assert rows[3] == FAMILY_HEADINGS
    assert [row[5] for row in rows[4:]] == [
        "Cannot attend Mass or prayer services",
        "Cannot contribute financially",
    ]
    assert rows[5][-4:] == ["To enter by hand", "", "", ""]
    book = workbook(shaped)
    assert [cell.value for cell in book["Families"]["F"]][1:] == [
        "Cannot attend Mass or prayer services",
        "Cannot contribute financially",
    ]
    details = dict(book["Report information"].iter_rows(values_only=True))
    assert details["Family rows in this file"] == "2"
    assert row_count(shaped) == 3
    assert summary_line(shaped) == (
        "1 Member cannot participate in Ministries; 1 Family cannot attend "
        "Mass; 1 Family cannot contribute financially."
    )


def test_pdf_heading_names_cannot_contribute_while_it_is_listed(monkeypatch):
    """A Family that cannot contribute isn't under a heading about Mass alone
    (#4077), and the longer heading fits the page."""
    _, _, captions = captured_pdf(monkeypatch, with_contribution())
    assert [caption for caption, _ in captions] == [
        MEMBER_CAPTION,
        "Families that cannot attend Mass or prayer services, "
        "or cannot contribute financially",
    ]
    width = pdf_design.text_width(FAMILY_GIVE_CAPTION, pdf_design.LABEL_SIZE, "bold")
    assert width < pdf_design.BODY_WIDTH


def test_without_ministries_the_files_hold_only_the_families(monkeypatch):
    """A campaign that doesn't ask about Ministries (#3895) gets one table in
    each file, and nothing counts Members."""
    from parishkit.stewardship.reports.limitations import at_stage, summary_line

    shaped = with_contribution() | {"members": [], "no_ministries": True}
    rows = list(
        csv.reader(io.StringIO(limitations_csv(shaped, UTC).decode("utf-8-sig")))
    )
    assert rows[0] == FAMILY_HEADINGS and len(rows) == 3
    book = workbook(shaped)
    assert book.sheetnames == ["Families", "Report information"]
    details = dict(book["Report information"].iter_rows(values_only=True))
    assert "Members in this file" not in details
    assert details["Family rows in this file"] == "2"
    assert summary_line(shaped) == (
        "1 Family cannot attend Mass; 1 Family cannot contribute financially."
    )
    # The page's Stage filter keeps the mark, so its file does too.
    assert at_stage(shaped, "to_review")["no_ministries"] is True
    _, _, captions = captured_pdf(monkeypatch, shaped)
    assert [caption for caption, _ in captions] == [FAMILY_GIVE_CAPTION]


def test_every_stage_counts_a_cannot_contribute_row_at_a_pledges_stage():
    """A pledge To enter by hand matches no Limitations Stage choice, so
    Every stage lists and counts it; the To review choice does not."""
    from parishkit.stewardship.reports.limitation_worklist import (
        WorklistQuery,
        answer_rows,
        at_stage,
        worklist_page,
    )
    from parishkit.stewardship.web.tables import paginate

    shaped = with_contribution()
    shown, counts = at_stage(answer_rows(shaped), "all")
    query = WorklistQuery(stage="all")
    table = paginate(shown, {})
    worklist, _ = worklist_page(counts, query, table, "/limitations/", mutable=True)
    choices = dict(worklist.stage_choices)
    assert choices["all"] == "Every stage (3)"
    assert choices["to_review"] == "To review (1)"
    (row,) = [r for r in worklist.rows if r["kind"] == "cannot_give"]
    assert row["icons"] == [] and row["kinds"] == ""
    assert row["elsewhere"]["aria_label"] == (
        "Open in Pledges: the answer of Example (Family DUID 10)"
    )


def test_cannot_contribute_needs_pledges_access_and_show_everything(monkeypatch):
    """No row for a viewer without Pledges' FINANCIAL_DETAIL or with Show
    narrowed, and a Pledges read that cannot be shaped leaves the rows out
    instead of failing the page."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.reports import pledge_review_views

    nobody = Principal(uuid4(), frozenset(), frozenset())
    staff = Principal(uuid4(), frozenset({"staff"}), frozenset())
    campaign = UUID(int=9)
    assert limitations.cannot_contribute(campaign, LimitationsQuery(), nobody) == []
    narrowed = LimitationsQuery(show="cannot_attend")
    assert limitations.cannot_contribute(campaign, narrowed, staff) == []

    asked = []

    def broken(*args, **options):
        """A Pledges read whose stage disagrees with its selection."""
        asked.append(options)
        raise ValueError("The pledge review stage disagrees with its selection.")

    monkeypatch.setattr(pledge_review_views, "pledge_rows", broken)
    staff = Principal(uuid4(), frozenset({"staff"}), frozenset(), pledges=True)
    assert limitations.cannot_contribute(campaign, LimitationsQuery(), staff) == []
    # It shows no amount of ParishSoft's, so it has none read (#4459).
    assert asked == [{"scope": None, "amounts": False}]
