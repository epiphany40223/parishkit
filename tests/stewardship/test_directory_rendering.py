"""Directory export files: plain one-row-per-Family columns without startup."""

import csv
import io
from datetime import UTC, datetime

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports.directory_documents import (
    ADDRESS_DETAIL,
    ADDRESS_NOTE,
    CODE_HEADINGS,
    EMAIL_HEADING,
    HEAD_EMAILS_DETAIL,
    POSTAL_HEADINGS,
    STAFF_HEADING,
    UNADDRESSED_DETAIL,
    UNNAMED_DETAIL,
    addressee,
    directory_document,
    head_names,
)
from parishkit.stewardship.reports.directory_rendering import (
    address_blocks,
    directory_frame,
    directory_table,
    render_directory,
    table_rows,
)
from parishkit.stewardship.reports.pdf_design import CELL_PAD, text_width
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

SHARED = [{"value": "williams@example.org", "valid": True}]
EMAILS = "Aaron Williams and Isabelle Williams: williams@example.org"

MOMENT = datetime(2026, 10, 2, 13, tzinfo=UTC)
ADDRESS = dict(
    primaryAddress1="1 Sample St",
    primaryAddress2=None,
    primaryAddress3="Apt 4",
    primaryCity="Town",
    primaryState="KY",
    primaryPostalCode="40223",
    primaryZipPlus="1234",
)


def item(**values):
    """One captured Family row with every field the renderers read."""
    return (
        dict(
            family_name="=Sample Family",
            family_duid=12345,
            code="ABCDEFGH",
            # Both heads share one address, so the export names it once.
            heads=[
                {
                    "name": "Aaron Williams",
                    "first": "Aaron",
                    "last": "Williams",
                    "emails": SHARED,
                },
                {
                    "name": "Isabelle Williams",
                    "first": "Isabelle",
                    "last": "Williams",
                    "emails": SHARED,
                },
            ],
            phones=[dict(owner="Family", kind="home", value="202-555-0123")],
            address=ADDRESS,
            mailable=True,
        )
        | values
    )


def formula_item():
    """A Family whose shown name starts with a spreadsheet formula sign.

    The heads of ``item`` have another surname than its "=Sample Family", so
    their surname leads the shown name (#2320); this Family's head shares
    its surname, so "=Williams" leads.
    """
    head = {"name": "Aaron =Williams", "first": "Aaron", "last": "=Williams"}
    return item(family_name="=Williams", heads=[head | {"emails": SHARED}])


def document(rows, *, postal=False, reach="any", testing=False):
    """Build a document the way the export worker does."""
    payload = dict(
        metadata=dict(
            name="Annual campaign",
            id="campaign",
            source_id="source",
            source_generation=1234,
            source_as_of=MOMENT.isoformat(),
        ),
        total=len(rows),
        rows=rows,
    )
    return directory_document(
        payload,
        {
            "filters": {
                "search": "",
                "reason": "any",
                "phone": "yes",
                "response": "any",
                "sort": "name",
                "reach": reach,
            },
            "postal": postal,
            "exact": False,
        },
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="America/Detroit",
        testing=testing,
    )


def csv_rows(report):
    """Render CSV and parse it back."""
    output = io.BytesIO()
    render_directory(report, output, format="csv")
    return list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))


@pytest.mark.parametrize(
    "heads,expected",
    [
        ([], ""),
        ([{"name": "Ann Lee", "first": "Ann", "last": "Lee"}], "Ann Lee"),
        (
            [
                {"name": "Aaron Williams", "first": "Aaron", "last": "Williams"},
                {"name": "Isabelle Smith", "first": "Isabelle", "last": "Smith"},
            ],
            "Aaron Williams and Isabelle Smith",
        ),
        # A shared surname is said once even when another surname is present.
        (
            [
                {"name": "Aaron Williams", "first": "Aaron", "last": "Williams"},
                {"name": "Isabelle Williams", "first": "Isabelle", "last": "Williams"},
                {"name": "Carol Smith", "first": "Carol", "last": "Smith"},
            ],
            "Aaron and Isabelle Williams and Carol Smith",
        ),
        (
            [
                {"name": "A Ng", "first": "A", "last": "Ng"},
                {"name": "B Ng", "first": "B", "last": "Ng"},
                {"name": "C Ng", "first": "C", "last": "Ng"},
            ],
            "A, B and C Ng",
        ),
        (
            [{"name": "Old Capture"}, {"name": "Second Head"}],
            "Old Capture and Second Head",
        ),
    ],
)
def test_head_names_join_naturally(heads, expected):
    """First names group under each shared surname (heads_salutation_name)."""
    assert head_names(heads) == expected


def test_code_directory_csv_has_exactly_seven_plain_columns():
    """No record column, no metadata row: a header and one row per Family.

    Family is the surname, then the heads of household; heads of another
    surname are shown in full. ParishSoft status follows it, blank for a
    current Family (#1216). Family head emails comes last (#604).
    """
    rows = csv_rows(document([item(family_duid=12345 + index) for index in range(52)]))
    assert rows[0] == [*CODE_HEADINGS, STAFF_HEADING, EMAIL_HEADING]
    assert len(rows) == 53
    # Family, ParishSoft status, Family DUID, Envelope number (#932, #933)
    # and Family code.
    assert rows[1] == [
        "Williams, Aaron and Isabelle",
        "",
        "12345",
        "",
        "ABCDEFGH",
        "",
        EMAILS,
    ]
    rows = csv_rows(document([item(envelope="4711")]))
    assert rows[1][3] == "4711"
    assert csv_rows(document([formula_item()]))[1][0] == "'=Williams, Aaron"
    rows = csv_rows(document([item(family_name="Williams")]))
    assert rows[1][0] == "Williams, Aaron and Isabelle"
    # A Family no longer active keeps its name; the mark is its own cell.
    rows = csv_rows(document([item(family_name="Williams", active=False)]))
    assert rows[1][:2] == ["Williams, Aaron and Isabelle", "No longer in this campaign"]


def test_unreachable_directory_adds_phone_numbers():
    """The "neither email nor mail" list adds phones for follow-up calls."""
    rows = csv_rows(document([item()], reach="neither"))
    assert rows[0] == [
        *CODE_HEADINGS,
        STAFF_HEADING,
        "Phone numbers",
        EMAIL_HEADING,
    ]
    assert rows[1][-2:] == ["Family (home): +1 (202) 555-0123", EMAILS]


def test_postal_csv_is_a_mail_merge_of_every_filtered_family():
    """Addressee, compacted address lines and ZIP+4; unmailable rows blanked."""
    report = document(
        [
            item(),
            item(
                family_duid=2,
                family_name="No Street",
                address={"primaryCity": "X"},
                mailable=False,
            ),
            item(family_duid=3, heads=[], address=ADDRESS | {"primaryZipPlus": ""}),
        ],
        postal=True,
    )
    assert report.unaddressed == 1 and report.item_count == 3
    rows = csv_rows(report)
    # The mail-merge columns keep their names and order; the emails come last.
    assert rows[0] == list(POSTAL_HEADINGS) and POSTAL_HEADINGS[-1] == EMAIL_HEADING
    assert rows[1] == [
        "12345",
        "'=Sample Family",
        "Aaron and Isabelle Williams",
        "Aaron and Isabelle Williams",
        "1 Sample St",
        "Apt 4",
        "",
        "Town",
        "KY",
        "40223-1234",
        "ABCDEFGH",
        EMAILS,
    ]
    # No usable address: the row stays, its Addressee and address are blank.
    assert rows[2] == [
        "2",
        "No Street",
        "",
        "Aaron and Isabelle Williams",
        *[""] * 6,
        "ABCDEFGH",
        EMAILS,
    ]
    # No heads: the Family name addresses the envelope.
    assert (
        rows[3][2] == "'=Sample Family" and rows[3][3] == "" and rows[3][9] == "40223"
    )
    assert len(rows) == 4
    details = dict(report.metadata)
    assert details["Families in this file"] == "3"
    assert details[UNADDRESSED_DETAIL] == "1"
    assert details["Filters applied"] == "Phone available: Yes"


def test_a_family_with_no_name_is_not_addressed_by_the_words_for_it():
    """No envelope says "Name not recorded in ParishSoft" (#4077): it says
    "Family", as email greets one, and the row and the count point to it."""
    nameless = item(family_duid=2, family_name=NAME_NOT_RECORDED, heads=[])
    report = document(
        [
            item(),
            nameless,
            # Its heads are named, so the letter is addressed to them.
            item(family_duid=3, family_name=NAME_NOT_RECORDED),
            # No usable address either: no letter, so it isn't counted.
            nameless | {"family_duid": 4, "mailable": False, "address": {}},
        ],
        postal=True,
    )
    rows = csv_rows(report)
    assert [row[0] for row in rows[1:]] == ["12345", "2", "3", "4"]
    assert rows[2][1:5] == [NAME_NOT_RECORDED, "Family", "", "1 Sample St"]
    assert rows[3][2] == "Aaron and Isabelle Williams"
    assert rows[4][2] == ""
    assert dict(report.metadata)[UNNAMED_DETAIL] == "1"
    assert f"{UNNAMED_DETAIL}: 1" in directory_frame(report).details[0]
    blocks = list(address_blocks(report))
    assert blocks[1][0] == ("Family", "title")
    assert blocks[1][-1][0].startswith(f"Family: {NAME_NOT_RECORDED} · ParishSoft DUID")
    # The page's Addressee column asks the same function.
    assert addressee([], NAME_NOT_RECORDED) == "Family"
    # A file without such a row says nothing about it.
    usual = document([item()], postal=True)
    assert UNNAMED_DETAIL not in dict(usual.metadata)


# A filtered set mixing Families with and without a usable mailing address,
# in the order the filters list them; "mailable" is the SQL's verdict.
MIXED = (
    (1, True, ADDRESS),
    (2, False, {"primaryAddress1": "2 Street Only", "primaryState": "KY"}),
    (3, True, ADDRESS | {"primaryAddress3": None, "primaryZipPlus": ""}),
    (4, False, {}),
    (5, True, ADDRESS),
)


@pytest.mark.parametrize("format", ["csv", "xlsx"])
def test_mail_merge_holds_exactly_the_filtered_rows(format):
    """Every filtered Family is a row, in order; no address means blank columns.

    The file must match the page (#202): unaddressable Families are not
    dropped, and none of their partial address leaks into the columns.
    """
    report = document(
        [
            item(family_duid=duid, mailable=usable, address=address)
            for duid, usable, address in MIXED
        ],
        postal=True,
    )
    if format == "csv":
        rows = csv_rows(report)
    else:
        output = io.BytesIO()
        render_directory(report, output, format=format)
        book = load_workbook(output)
        rows = [
            ["" if cell is None else str(cell) for cell in row]
            for row in book["Families"].iter_rows(values_only=True)
        ]
        book.close()
    assert rows[0] == list(POSTAL_HEADINGS)
    assert [row[0] for row in rows[1:]] == [str(duid) for duid, _, _ in MIXED]
    for row, (_, usable, _) in zip(rows[1:], MIXED, strict=True):
        mailing = [row[2], *row[4:10]]
        if usable:
            assert row[2] == "Aaron and Isabelle Williams" and row[4] == "1 Sample St"
        else:
            assert mailing == [""] * 7
        # Family, heads and code are always there for follow-up.
        assert row[3] == "Aaron and Isabelle Williams" and row[10] == "ABCDEFGH"
    assert report.unaddressed == 2
    assert dict(report.metadata)["Families in this file"] == "5"
    assert dict(report.metadata)[UNADDRESSED_DETAIL] == "2"


def test_postal_pdf_blocks_name_a_missing_mailing_address():
    """The PDF keeps an unaddressable Family's block and says why it is empty."""
    report = document(
        [item(), item(family_duid=2, mailable=False, address={})], postal=True
    )
    blocks = list(address_blocks(report))
    assert len(blocks) == 2
    assert blocks[0][0] == ("Aaron and Isabelle Williams", "title")
    # Said in words (and set as a warning), never by color alone.
    assert blocks[1][0] == ("No usable mailing address", "warning")
    assert "ParishSoft DUID 2" in " ".join(text for text, _ in blocks[1])


def test_only_the_postal_file_says_whose_address_it_holds():
    """In its report details and in the PDF's header (#4043)."""
    postal, codes = document([item()], postal=True), document([item()])
    assert dict(postal.metadata)[ADDRESS_DETAIL] == ADDRESS_NOTE
    assert ADDRESS_NOTE in directory_frame(postal).details
    assert ADDRESS_DETAIL not in dict(codes.metadata)
    assert ADDRESS_NOTE not in directory_frame(codes).details


def test_xlsx_and_pdf_carry_the_same_columns_and_details():
    """XLSX has the plain sheet; PDF fits the table with details in the header."""
    report = document([item()])
    output = io.BytesIO()
    render_directory(report, output, format="xlsx")
    book = load_workbook(output)
    sheet = book["Families"]
    assert tuple(cell.value for cell in sheet[1]) == (
        *CODE_HEADINGS,
        STAFF_HEADING,
        EMAIL_HEADING,
    )
    assert sheet["G2"].value == EMAILS
    assert sheet["A2"].value == "Williams, Aaron and Isabelle"
    book.close()
    output = io.BytesIO()
    render_directory(document([formula_item()]), output, format="xlsx")
    book = load_workbook(output)
    sheet = book["Families"]
    assert sheet["A2"].value == "=Williams, Aaron"
    assert sheet["A2"].data_type == "s"
    assert dict(
        (row[0].value, row[1].value) for row in book["Report information"].iter_rows()
    )["Privacy"].startswith("Sensitive: Family codes.")
    book.close()
    cells = directory_table(report).cells(report.rows[0])
    assert "".join(cells[0]) == "Williams, Aaron and Isabelle"
    assert cells[4] == ["ABCDEFGH"] and "".join(cells[6]) == EMAILS
    for postal in (False, True):
        output = io.BytesIO()
        assert render_directory(document([item()], postal=postal), output, format="pdf")
        assert output.getvalue().startswith(b"%PDF")


@pytest.mark.parametrize("format", ["csv", "xlsx", "pdf"])
@pytest.mark.parametrize("postal", [False, True])
def test_empty_directory_exports_still_render(format, postal):
    """An empty selection is a labeled, header-only file, not an error."""
    report = document([], postal=postal)
    output = io.BytesIO()
    render_directory(report, output, format=format)
    assert output.getvalue()
    assert dict(report.metadata)["Families in this file"] == "0"


def test_captures_without_the_mailable_flag_use_the_same_rule():
    """Older captures lack the SQL flag; the Python rule decides the same way."""
    old = [
        {key: value for key, value in item().items() if key != "mailable"},
        {
            key: value
            for key, value in item(address={"primaryAddress1": "1 St"}).items()
            if key != "mailable"
        },
    ]
    report = document(old, postal=True)
    assert report.unaddressed == 1 and len(report.rows) == 2
    assert report.rows[1][2] == "" and report.rows[1][4:10] == ("",) * 6


def test_testing_note_is_a_report_detail_never_a_csv_row():
    """Testing-mode files say live codes wait for go-live, outside the columns."""
    payload = dict(
        metadata=dict(
            name="Annual campaign",
            id="campaign",
            source_id="source",
            source_generation=1,
            source_as_of=MOMENT.isoformat(),
        ),
        total=1,
        rows=[item()],
    )
    parameters = {
        "filters": {"search": "", "reason": "any", "phone": "any"},
        "postal": False,
        "exact": False,
    }
    common = dict(
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="UTC",
    )
    testing = directory_document(payload, parameters, testing=True, **common)
    live = directory_document(payload, parameters, **common)
    note = dict(testing.metadata)["Testing mode"]
    assert "keep working after go-live" in note
    # Staff download this file too, and can't send a test (#4195).
    assert "an Administrator can send a test invitation" in note
    assert "Testing mode" not in dict(live.metadata)
    assert csv_rows(testing) == csv_rows(live)
    output = io.BytesIO()
    assert render_directory(testing, output, format="pdf")


@pytest.mark.parametrize("role", ["administrator", "staff"])
@pytest.mark.parametrize("mode,shown", [("testing", True), ("production", False)])
def test_testing_codes_context_follows_the_mode_and_role(
    monkeypatch, mode, shown, role
):
    """The directory and export pages explain codes' use only in Testing mode.

    Only an Administrator gets the link to the chosen-Family test page, the
    one role that may open it (#591).
    """
    from types import SimpleNamespace
    from uuid import uuid4

    from parishkit.stewardship.accounts import (
        assisted_entry,
        campaign_family_test,
        runtime_models,
    )
    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.campaigns import models
    from parishkit.stewardship.reports.directories import testing_codes_context

    runtime = SimpleNamespace(mode=mode)
    monkeypatch.setattr(
        runtime_models.SystemConfiguration,
        "objects",
        SimpleNamespace(first=lambda: runtime),
    )
    monkeypatch.setattr(
        models.Campaign,
        "objects",
        SimpleNamespace(filter=lambda **_: SimpleNamespace(first=lambda: "c")),
    )
    monkeypatch.setattr(
        campaign_family_test, "chosen_family_test_url", lambda *_: "/test-send"
    )
    monkeypatch.setattr(assisted_entry, "campaign_refusal", lambda *_: None)
    principal = Principal(uuid4(), frozenset({role}), frozenset())
    context = testing_codes_context("campaign", principal)
    administrator = role == "administrator"
    assert context["testing_codes"] is shown
    assert context["family_test_url"] == (
        "/test-send" if shown and administrator else None
    )
    if shown:
        assert context["testing_codes_administrator"] is administrator
        assert context["testing_codes_refusal"] is None


@pytest.mark.parametrize("given", ["unread", None, "no_rehearsal", "other"])
def test_testing_codes_follow_open_forms_rule(monkeypatch, given):
    """The note follows Open form's one rule (#3154, #3170).

    It asks that rule itself unless the page already has, so a page that
    also says why Open form is refused (the directory) reads the rehearsal
    once, and a page that has no Open form (the export status page) still
    says what the directory says.
    """
    from types import SimpleNamespace
    from uuid import uuid4

    from parishkit.stewardship.accounts import assisted_entry, runtime_models
    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.campaigns import models
    from parishkit.stewardship.reports.directories import testing_codes_context

    runtime = SimpleNamespace(mode="testing")
    monkeypatch.setattr(
        runtime_models.SystemConfiguration,
        "objects",
        SimpleNamespace(first=lambda: runtime),
    )
    monkeypatch.setattr(
        models.Campaign,
        "objects",
        SimpleNamespace(filter=lambda **_: SimpleNamespace(first=lambda: "c")),
    )
    asked, found = [], assisted_entry.Refusal("dates_passed")
    monkeypatch.setattr(
        assisted_entry,
        "campaign_refusal",
        lambda campaign, system: asked.append((campaign, system)) or found,
    )
    principal = Principal(uuid4(), frozenset({"staff"}), frozenset())
    if given == "unread":
        context = testing_codes_context("campaign", principal)
        assert asked == [("c", runtime)]
        assert context["testing_codes_refusal"] == found
    else:
        refused = given and assisted_entry.Refusal(given)
        context = testing_codes_context("campaign", principal, refused=refused)
        assert asked == []
        assert context["testing_codes_refusal"] == refused


def test_pdf_table_rows_fit_the_page_with_phones_and_emails():
    """Wrapped cells keep the widest table (phones and emails) on the page.

    Every wrapped line fits its column by the font's own glyph widths, the
    columns fill exactly the body width, and a cell's lines rejoin to the
    whole value: nothing is clipped or dropped.
    """
    from parishkit.stewardship.reports.pdf_design import BODY_SIZE, BODY_WIDTH

    long = [{"value": "a.very.long.address.for.wrapping@example.org", "valid": True}]
    report = document(
        [item(heads=[{"name": "Ann Lee", "emails": long}])], reach="neither"
    )
    table = directory_table(report)
    assert sum(table.widths) == pytest.approx(BODY_WIDTH)
    cells = table.cells(report.rows[0])
    for cell, width in zip(cells, table.widths, strict=True):
        assert all(text_width(line, BODY_SIZE) <= width - 2 * CELL_PAD for line in cell)
    assert "".join(cells[-1]) == (
        "Ann Lee: a.very.long.address.for.wrapping@example.org"
    )
    # In the PDF each phone starts its own line and fits it unbroken.
    phones = [
        dict(owner="Isabelle Williams", kind="mobile", value="202-555-0123"),
        dict(owner="Family", kind="home", value="202-555-0100"),
    ]
    report = document([item(phones=phones)], reach="neither")
    [row] = table_rows(report)
    assert directory_table(report).cells(row)[6] == [
        "Isabelle Williams (mobile): +1 (202) 555-0123;",
        "Family (home): +1 (202) 555-0100",
    ]
    # CSV and XLSX keep the one-line cell.
    assert report.rows[0][6].count("\n") == 0


def test_a_family_records_address_is_in_the_code_list_only():
    """All three files have it in the emails cell; the mail merge never (#4473)."""
    head = {"name": "Ann Lee", "first": "Ann", "last": "Lee", "emails": []}
    row = item(
        heads=[head],
        family_record_emails=[{"value": "home@example.org", "valid": True}],
    )
    expected = (
        "Ann Lee: (no email); Family record: home@example.org (not used for "
        "campaign email: add it to a head's record in ParishSoft only if it is "
        "that head's)"
    )
    report = document([row])
    assert report.headings[-1] == EMAIL_HEADING
    assert csv_rows(report)[1][-1] == expected
    output = io.BytesIO()
    render_directory(report, output, format="xlsx")
    book = load_workbook(output)
    assert list(book["Families"].values)[1][-1] == expected
    book.close()
    # The PDF's cell starts a line for it, and every line fits its column.
    [cells] = table_rows(report)
    assert cells[-1] == expected.replace("; ", ";\n")
    assert render_directory(report, io.BytesIO(), format="pdf")
    postal = document([row], postal=True)
    assert postal.rows[0][-1] == "Ann Lee: (no email)"
    assert "home@example.org" not in str(csv_rows(postal))


def test_current_head_emails_are_dated_in_the_report_details():
    """Emails read from newer data than the capture say how current they are.

    The detail is in the XLSX information sheet and the PDF header, never a
    CSV row; without it (the capture's own source) nothing is added (#604).
    """
    later = datetime(2026, 10, 9, 15, tzinfo=UTC)
    payload = dict(
        metadata=dict(
            name="Annual campaign",
            id="campaign",
            source_id="source",
            source_generation=1,
            source_as_of=MOMENT.isoformat(),
        ),
        total=1,
        rows=[item()],
    )
    parameters = {
        "filters": {"search": "", "reason": "any", "phone": "any"},
        "postal": False,
        "exact": False,
    }
    common = dict(
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="America/Detroit",
    )
    current = directory_document(payload, parameters, head_emails_as_of=later, **common)
    captured = directory_document(payload, parameters, **common)
    details = dict(current.metadata)
    assert details[HEAD_EMAILS_DETAIL] == later
    assert HEAD_EMAILS_DETAIL not in dict(captured.metadata)
    assert csv_rows(current) == csv_rows(captured)
    output = io.BytesIO()
    render_directory(current, output, format="xlsx")
    book = load_workbook(output)
    information = {
        row[0].value: row[1].value for row in book["Report information"].iter_rows()
    }
    book.close()
    assert HEAD_EMAILS_DETAIL in information
    for postal in (False, True):
        report = directory_document(
            payload,
            parameters | {"postal": postal},
            head_emails_as_of=later,
            **common,
        )
        # The PDF header states it on every page.
        assert any(
            line.startswith(HEAD_EMAILS_DETAIL)
            for line in directory_frame(report).details
        )
        assert render_directory(report, io.BytesIO(), format="pdf")


def test_directory_pdf_draws_its_details_heading_note_and_pages(monkeypatch):
    """Pin what the shared page frame and table draw on each directory page.

    Every page repeats the title, the parish and campaign line, the capture
    time, the counts and filters line, the table heading, the privacy
    footer, the Testing note and "Page N of M". The response lists' PDF
    shares this frame and table drawing (``pdf_design``).
    """
    from matplotlib.backends.backend_pdf import PdfPages

    from parishkit.stewardship.reports import pdf_design

    pages, current = [], []
    text = pdf_design.Canvas.text
    save = PdfPages.savefig

    def record(canvas, x, y, value, *args, **kwargs):
        """Collect each drawn string for the page being drawn."""
        current.append(value)
        return text(canvas, x, y, value, *args, **kwargs)

    def savefig(pdf, figure, *args, **kwargs):
        """Close the page's text list, then save the page."""
        pages.append(list(current))
        current.clear()
        return save(pdf, figure, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", record)
    monkeypatch.setattr(PdfPages, "savefig", savefig)
    payload = dict(
        metadata=dict(
            name="Annual campaign",
            id="campaign",
            source_id="source",
            source_generation=1,
            source_as_of=MOMENT.isoformat(),
        ),
        total=40,
        rows=[item(family_duid=duid) for duid in range(1, 41)],
    )
    report = directory_document(
        payload,
        {
            "filters": {"search": "", "reason": "any", "phone": "any"},
            "postal": False,
            "exact": False,
        },
        testing=True,
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="UTC",
    )
    details = dict(report.metadata)
    frame = directory_frame(report)
    count = render_directory(report, io.BytesIO(), format="pdf")
    assert count == len(pages) > 1
    for number, drawn in enumerate(pages, 1):
        eyebrow, title, stamp, counts, *rest = drawn
        assert eyebrow == "SAMPLE PARISH · ANNUAL CAMPAIGN"
        assert title == "Family-code directory"
        assert stamp == "Captured October 2, 2026 at 1:00 PM UTC (UTC)"
        assert counts.startswith("40 Families in this file · Filters: ")
        assert f"Page {number} of {count}" in rest
        # The heading row repeats, each heading wrapped to its column.
        assert all(
            line in rest
            for cell in directory_table(report).heading_cells
            for line in cell
        )
        assert [line for kind, line in frame.footer_lines if kind == "notice"] == [
            details["Privacy"]
        ]
        assert details["Privacy"] in rest
        assert any(details["Testing mode"].startswith(line) for line in rest)


def test_response_columns_and_checks_follow_the_page():
    """Family leads, then the fixed identity columns and Family code (#932).

    Submissions, What to check and the dates follow Family code, so the code
    never moves with the chosen response columns.

    A Family no longer active in ParishSoft is marked in its Family cell,
    and one the data no longer has at all is named as such. The details say
    when the responses were counted and which filters applied.
    """
    rows = [
        item(
            envelope=0,
            submitted_at="2026-10-01T13:00:00+00:00",
            last_submitted_at="2026-10-02T13:00:00+00:00",
            submissions=2,
            envelope_zero=True,
        ),
        item(family_duid=2, family_name=None, heads=[], active=False, submissions=3),
    ]
    payload = dict(
        metadata=dict(
            name="Annual campaign",
            source_as_of=MOMENT.isoformat(),
            counted_at=MOMENT.isoformat(),
        ),
        total=2,
        rows=rows,
    )
    filters = {
        "search": "",
        "reason": "any",
        "phone": "any",
        "response": "more-than-once",
        "sort": "submissions_desc",
        "reach": "any",
        "check": "envelope",
    }
    report = directory_document(
        payload,
        {"filters": filters, "postal": False, "exact": False, "responses": True},
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="America/Detroit",
    )
    assert report.headings == (
        "Family",
        "ParishSoft status",
        "Family DUID",
        "Envelope number",
        "Family code",
        "Submissions",
        "What to check",
        "First submitted",
        "Last submitted",
        STAFF_HEADING,
        EMAIL_HEADING,
    )
    output = io.BytesIO()
    render_directory(report, output, format="csv")
    lines = list(csv.reader(io.StringIO(output.getvalue().decode("utf-8-sig"))))
    assert lines[1][:9] == [
        "Williams, Aaron and Isabelle",
        "",
        "12345",
        "0",
        "ABCDEFGH",
        "2",
        "Envelope number 0",
        "2026-10-01 09:00:00-04:00",
        "2026-10-02 09:00:00-04:00",
    ]
    # A Family the data no longer has: no name, and the shared words in
    # their own column (#1216).
    assert lines[2][:9] == [
        "",
        "Not in ParishSoft",
        "2",
        "",
        "ABCDEFGH",
        "3",
        "",
        "",
        "",
    ]
    # The PDF prints the same cells as the page: compact times in the
    # display time zone and grouped counts.
    [first, _] = table_rows(report)
    assert first[5] == "2"
    assert first[7].startswith("Oct 1, 2026")
    details = dict(report.metadata)
    assert details["Responses counted at"].hour == 9
    assert "Response: Submitted more than once" in details["Filters applied"]
    assert "ParishSoft data to check: Envelope number 0" in details["Filters applied"]
    assert "Response columns included" in details["Filters applied"]
    # A Production capture does not name its mode; it is the default.
    assert "Responses shown" not in details
    for format in ("xlsx", "pdf"):
        output = io.BytesIO()
        render_directory(report, output, format=format)
        assert output.getvalue()
    # A Testing rehearsal capture says whose responses it holds (#933), as a
    # report detail, and leaves out the mark of a live response (#4326).
    testing = directory_document(
        payload,
        {
            "filters": filters,
            "postal": False,
            "exact": False,
            "responses": True,
            "mode": "testing",
            "epoch": "00000000-0000-0000-0000-000000000007",
        },
        parish_name="Sample Parish",
        captured_at=MOMENT,
        requested_at=MOMENT,
        timezone="America/Detroit",
    )
    assert dict(testing.metadata)["Responses shown"] == "Testing rehearsal"
    assert testing.headings == tuple(
        name for name in report.headings if name != STAFF_HEADING
    )
    assert {len(row) for row in testing.rows} == {len(testing.headings)}
    assert len(testing.rows) == len(report.rows)


def test_every_format_says_whether_staff_entered_the_response():
    """Yes, No, or blank without a live response (#4326), as the page's mark; the
    mail merge, whose columns are fixed, doesn't have it."""
    rows = [
        item(family_duid=duid, staff_entered=entered)
        for duid, entered in ((1, True), (2, False), (3, None))
    ]
    report = document(rows)
    place = report.headings.index("Entered by Staff")
    assert place == len(report.headings) - 2
    assert [row[place] for row in csv_rows(report)[1:]] == ["Yes", "No", ""]
    assert [row[place] for row in table_rows(report)] == ["Yes", "No", ""]
    output = io.BytesIO()
    render_directory(report, output, format="xlsx")
    sheet = load_workbook(output).worksheets[0]
    assert [cell.value for cell in list(sheet.columns)[place]] == [
        "Entered by Staff",
        "Yes",
        "No",
        None,
    ]
    assert document(rows, postal=True).headings == POSTAL_HEADINGS
