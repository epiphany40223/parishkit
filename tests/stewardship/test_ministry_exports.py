"""Fast exact-output and current-scope tests without database bootstrap."""

import csv
import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.accounts.configuration_models import (
    AppliedConfigurationVersion,
    Parish,
)
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.audit.schemas import Action, ContextKind, Outcome, sanitize
from parishkit.stewardship.reports import export_services
from parishkit.stewardship.reports.exact_models import ExactExportRequest
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.information_rendering import (
    information_records,
    render_information,
)
from parishkit.stewardship.reports.ministry_documents import ministry_document
from parishkit.stewardship.reports.ministry_exports import scope_authorized

from .test_information_rendering import card_text

AUDIT_SCOPE_CASES = (
    ({"ministry_duids": [], "ministry_operational": False}, True),
    ({"ministry_duids": [1, 4, 2**31 - 1], "ministry_operational": True}, True),
    *(
        ({"ministry_duids": value}, False)
        for value in (
            None,
            "private",
            {"name": "private"},
            ["private"],
            [True],
            [0],
            [-1],
            [2**31],
            [1.0],
            [1, 1],
            [9, 4],
            [[1]],
        )
    ),
    *(
        ({"ministry_operational": value}, False)
        for value in (None, "true", "private", 1, [], {})
    ),
)


@pytest.mark.parametrize("kind", ["exact", "participation", "ministry"])
def test_shared_audit_preserves_each_request_model(monkeypatch, kind):
    """Exact-generation requests share the audit helper but have no report field."""
    configuration = AppliedConfigurationVersion(parish=Parish())
    request = (ExactExportRequest if kind == "exact" else ExportRequest)(
        configuration=configuration,
        campaign_id=uuid4(),
        format="xlsx",
    )
    if kind != "exact":
        request.report = kind
        request.authorization_scope = {
            "operational": False,
            "ministries": [4, 9],
            "result_ministries": [4],
        }
    recorded = []
    monkeypatch.setattr(
        export_services,
        "record_action",
        lambda action, **evidence: recorded.append((action, evidence)),
    )
    actor = uuid4()
    export_services.audit(
        Action.EXPORT_REQUESTED, request, actor, outcome=Outcome.STARTED, count=1
    )
    assert len(recorded) == 1
    actual_action, evidence = recorded[0]
    assert actual_action == Action.EXPORT_REQUESTED
    assert evidence["subject_id"] == request.pk
    assert evidence["campaign_id"] == request.campaign_id
    # Ownership is derived in SQL from the active Parish, never the pinned one.
    assert evidence["current_parish"] is True
    assert "parish_id" not in evidence
    assert evidence["actor_id"] == actor
    # Each names its report kind (a latest-data export is participation)
    # and format (#1398).
    report = "participation" if kind == "exact" else kind
    assert evidence["context"] == (
        {"outcome": Outcome.STARTED, "report": report, "format": "xlsx", "count": 1}
        | (
            {"ministry_duids": [4], "ministry_operational": False}
            if kind == "ministry"
            else {}
        )
    )


@pytest.mark.parametrize("kind", ["exact", "participation", "ministry"])
@pytest.mark.parametrize(
    "roles,scope,owner,permitted",
    [
        (("staff",), (), True, {"exact", "participation", "ministry"}),
        (("ministry_leader",), (4, 9), True, {"ministry"}),
        (("ministry_leader",), (9,), True, set()),
        (("staff",), (), False, set()),
        (("administrator",), (), False, {"exact", "participation", "ministry"}),
    ],
)
def test_shared_authorization_keeps_request_model_boundaries(
    monkeypatch,
    kind,
    roles,
    scope,
    owner,
    permitted,
):
    """Exact requests keep global report/ownership policy, never Ministry grants."""
    actor = Principal(uuid4(), frozenset(roles), frozenset(scope))
    request = (ExactExportRequest if kind == "exact" else ExportRequest)(
        requester_id=actor.identity if owner else uuid4(),
    )
    if kind != "exact":
        request.report = kind
        request.authorization_scope = {"operational": False, "ministries": [4, 9]}
    monkeypatch.setattr(export_services, "current_principal", lambda *_: actor)
    if kind in permitted:
        assert export_services.authorize(None, actor.identity, request=request) == actor
    else:
        with pytest.raises(PermissionError):
            export_services.authorize(None, actor.identity, request=request)


@pytest.mark.parametrize("report", ["family_directory", "postal_outreach"])
@pytest.mark.parametrize("codes", [True, False], ids=["codes", "no-codes"])
def test_directory_exports_recheck_family_codes(monkeypatch, report, codes):
    """A requester who loses Family codes can't reuse an earlier code export.

    Family codes are the Family pledges designation's (#3018): Staff without
    it never hold them.
    """
    actor = Principal(uuid4(), frozenset({"staff"}), frozenset(), pledges=codes)
    request = ExportRequest(requester_id=actor.identity, report=report)

    monkeypatch.setattr(export_services, "current_principal", lambda *_: actor)
    if codes:
        assert export_services.authorize(None, actor.identity, request=request) == actor
    else:
        with pytest.raises(PermissionError):
            export_services.authorize(None, actor.identity, request=request)
    # Other reports keep campaign reporting alone.
    other = ExportRequest(requester_id=actor.identity, report="participation")
    assert export_services.authorize(None, actor.identity, request=other) == actor


@pytest.mark.parametrize("pledges", [True, False], ids=["designated", "plain"])
def test_financial_exports_recheck_the_family_pledges_designation(monkeypatch, pledges):
    """Each Family's pledge in a financial file is the designation's (#3018).

    A Staff requester without it (or who loses it) can't fetch one.
    """
    actor = Principal(uuid4(), frozenset({"staff"}), frozenset(), pledges=pledges)
    request = ExportRequest(requester_id=actor.identity, report="financial")
    monkeypatch.setattr(export_services, "current_principal", lambda *_: actor)
    if pledges:
        assert export_services.authorize(None, actor.identity, request=request) == actor
    else:
        with pytest.raises(PermissionError):
            export_services.authorize(None, actor.identity, request=request)


@pytest.mark.parametrize("context,valid", AUDIT_SCOPE_CASES)
def test_retained_audit_scope_has_no_private_values(context, valid):
    """Audit scope permits only sorted unique DUIDs and a real privacy boolean."""
    if valid:
        safe = sanitize(ContextKind.ACTION, context)
        assert safe == context
        assert safe["ministry_duids"] is not context["ministry_duids"]
    else:
        with pytest.raises(ValueError):
            sanitize(ContextKind.ACTION, context)


def document(*, action="join", count=52, members=None, **extra):
    """Closed payload mirrors SQL capture, with hostile values and hidden contacts.

    ``members``, when given, is one dict of overrides per row instead of
    ``count`` copies of one row.
    """
    moment = datetime(2026, 9, 19, 15, tzinfo=UTC)
    row = (
        dict(
            member_name="=Example Member",
            member_duid=12345,
            proposed_id=None,
            ministry_duid=9,
            submitted_at=moment.isoformat(),
            state="new",
            outcome=None,
            current_role="Volunteer",
            gender="Unspecified",
            age=66,
            email_visibility="not_published",
            phone_visibility="not_published",
            emails=[{"value": "hidden@example.org"}],
            phones={"home": "hidden-phone"},
            address={"primaryAddress1": "1 Example Street"},
        )
        | extra
    )
    summary = dict(
        name="Example Ministry",
        duid=9,
        active=False,
        joining=3,
        leaving=1,
        unresolved=1,
        completed=3,
        requests=4,
    )
    rows = [row] * count if members is None else [row | item for item in members]
    count = len(rows)
    payload = dict(
        total=count,
        rows=rows,
        summaries=[summary],
        metadata=dict(
            name="Campaign",
            id="campaign",
            source_id="source",
            source_generation=1234,
            source_as_of=moment.isoformat(),
            observed_at=moment.isoformat(),
            report_date="2026-09-19",
            timezone="America/Detroit",
        ),
    )
    return ministry_document(
        payload,
        {"action": action, "filters": {}},
        parish_name="Sample Parish",
        requested_at=moment,
        timezone="America/Detroit",
    )


@pytest.mark.parametrize("action", ["join", "leave"])
def test_complete_columns_and_csv_privacy(action):
    """Every row survives export; hidden contacts and birth dates never become cells."""
    report = document(action=action)
    assert report.item_count == len(report.rows) == 52
    output = io.BytesIO()
    render_information(report, output, format="csv")
    rows = list(csv.reader(io.StringIO(output.getvalue().decode())))
    # Exactly the table (#966): headings, then one row per result.
    assert len(rows) == 53 and tuple(rows[0]) == report.headings
    assert "hidden" not in output.getvalue().decode()
    assert "Birth date" not in report.headings
    assert not {"Proposed Member reference", "Campaign reference"} & {
        *report.headings,
        *dict(report.metadata),
    }
    assert dict(report.metadata)["Requested at"].isoformat() == (
        "2026-09-19T11:00:00-04:00"
    )
    assert report.sheet_name == "Ministry requests"
    if action == "join":
        assert rows[-1][0] == "'=Example Member"
        assert "Not published" in report.rows[0]
    else:
        assert "Email" not in report.headings and "Phones" not in report.headings
        assert report.rows[0][-2] == "Volunteer"


@pytest.mark.parametrize(
    ("action", "contact"),
    [
        ("join", ("Gender", "Age", "Email", "Phones", "Known primary Family address")),
        ("leave", ("Current Ministry role",)),
    ],
)
def test_lists_follow_the_page_column_order(action, contact):
    """A list's download has the page's order (#932): Member, Member DUID,
    Status and Outcome (the page's "Status and outcome" cell, split),
    contact details (split by the page's own labels) or current role, then
    Submitted last.

    The list is one Ministry's, so its name and DUID head the file (report
    information) rather than repeat as columns, as they head the page.
    """
    report = document(action=action, count=1)
    assert report.headings == (
        "Member",
        "Member DUID",
        "Contact status",
        "Outcome",
        *contact,
        "Submitted",
    )
    assert report.rows[0][:2] == ("=Example Member", "12345")
    assert report.rows[0][-1].isoformat() == "2026-09-19T11:00:00-04:00"
    metadata = dict(report.metadata)
    # The Ministry is named; its DUID is neither a column nor a line (#1123).
    assert metadata["Ministry"] == "Example Ministry"
    assert "Ministry DUID" not in metadata
    assert "Ministry DUID" not in report.headings


@pytest.mark.parametrize(
    ("gender", "shown"),
    [("M", "Male"), ("u", "Unspecified"), ("X", "X"), (None, "Unavailable")],
)
def test_join_list_decodes_parishsoft_gender_codes(gender, shown):
    """A captured ParishSoft gender code exports as its census word (#1621)."""
    report = document(count=1, gender=gender)
    assert report.rows[0][report.headings.index("Gender")] == shown


def test_summary_capture_is_not_rendered():
    """The campaign-wide summary export was removed (#1126): a summary
    capture is refused rather than rendered."""
    with pytest.raises(ValueError):
        document(action="summary", count=1)


@pytest.mark.parametrize("action", ["join", "leave"])
def test_exports_show_no_assignee_and_legacy_assigned_reads_new(action):
    """Follow-up has no assignee (#552); an old `assigned` request reads New."""
    assert "Assignee" not in document(action=action).headings
    column = document(action=action).headings.index("Contact status")
    report = document(
        action=action, count=1, state="assigned", assignee="=leader@example.org"
    )
    assert report.rows[0][column] == "Not contacted"
    assert "=leader@example.org" not in report.rows[0]


@pytest.mark.parametrize(
    ("action", "expected"),
    [("join", "Declined / no longer interested"), ("leave", "Stayed in the Ministry")],
)
def test_exports_label_declined_by_request_kind(action, expected):
    """A list's download names a declined request in its kind's words (#1132)."""
    report = document(action=action, count=1, state="resolved", outcome="declined")
    assert report.rows[0][report.headings.index("Outcome")] == expected


@pytest.mark.parametrize("format", ["xlsx", "pdf"])
def test_rendered_ministry_formats_use_same_private_document(format):
    """Spreadsheet literals and complete PDF text preserve the narrowed projection."""
    report = document(count=1)
    output = io.BytesIO()
    render_information(report, output, format=format)
    if format == "xlsx":
        book = load_workbook(output)
        sheet = book[report.sheet_name]
        assert sheet["A2"].value == "=Example Member" and sheet["A2"].data_type == "s"
        assert "hidden" not in str(list(sheet.values))
        book.close()
    else:
        assert output.getvalue().startswith(b"%PDF")
        text = "\n".join(text for _, text in card_text(information_records(report)))
        assert "Not published" in text and "hidden" not in text


@pytest.mark.parametrize("format", ["csv", "xlsx", "pdf"])
def test_empty_capture_still_has_provenance(format):
    """No-result searches still generate a labeled, private report."""
    report = document(count=0)
    output = io.BytesIO()
    render_information(report, output, format=format)
    assert output.getvalue() and dict(report.metadata)["Matching results"] == "0"


@pytest.mark.parametrize(
    "roles,assigned,operational,scope,expected",
    [
        (("staff",), (), True, (4, 9), True),
        (("ministry_leader",), (9,), False, (9,), True),
        (("ministry_leader",), (9,), False, (4, 9), False),
        (("ministry_leader",), (9,), True, (9,), False),
        (("ministry_leader",), (9,), False, (), False),
        ((), (9,), False, (9,), False),
    ],
)
def test_retained_scope_requires_all_current_assignments(
    roles, assigned, operational, scope, expected
):
    """Losing captured scope denies the file, without partial-download fallback."""
    actor = Principal(uuid4(), frozenset(roles), frozenset(assigned))
    assert (
        scope_authorized(actor, {"operational": operational, "ministries": list(scope)})
        is expected
    )


@pytest.mark.parametrize("action", ["join", "leave"])
def test_a_member_added_on_the_form_reads_new_member(action):
    """No proposed Member reference in any format (#966): a Member added on
    the form reads "New Member" in its DUID column, as on the page, and the
    PDF card is titled with the name and those words."""
    from parishkit.stewardship.reports.information_rendering import (
        information_records,
    )

    proposed = "00000000-0000-4000-8000-000000000077"
    report = document(
        action=action,
        count=1,
        member_name="New Person",
        member_duid=None,
        proposed_id=proposed,
    )
    assert report.rows[0][report.headings.index("Member DUID")] == "New Member"
    assert proposed not in report.rows[0]
    _, card = information_records(report)
    assert card.title == "New Person (New Member)"


@pytest.mark.parametrize("action", ["join", "leave"])
def test_same_named_new_members_are_numbered_in_form_order(action):
    """Two New Members with one name get distinct rows (#966).

    They read "New Member 1" and "New Member 2" in form (proposed id)
    order, whatever the report's sort; each Member's rows share its label;
    a differently named New Member keeps the plain "New Member"; and every
    format carries the same labels with no proposed id.
    """
    first = "00000000-0000-4000-8000-000000000011"
    second = "00000000-0000-4000-8000-000000000022"
    other = "00000000-0000-4000-8000-000000000033"
    members = [
        dict(member_name=name, member_duid=None, proposed_id=proposed)
        for proposed, name in (
            (second, "Pat Doe"),
            (first, "Pat Doe"),
            (second, "Pat Doe"),
            (other, "Lee Roe"),
        )
    ]
    report = document(action=action, members=members)
    column = report.headings.index("Member DUID")
    labels = ["New Member 2", "New Member 1", "New Member 2", "New Member"]
    assert [row[column] for row in report.rows] == labels
    output = io.BytesIO()
    render_information(report, output, format="csv")
    text = output.getvalue().decode()
    assert [row[column] for row in list(csv.reader(io.StringIO(text)))[1:]] == labels
    output = io.BytesIO()
    render_information(report, output, format="xlsx")
    book = load_workbook(io.BytesIO(output.getvalue()))
    try:
        sheet = book[report.sheet_name]
        cells = [row[column] for row in sheet.iter_rows(min_row=2, values_only=True)]
    finally:
        book.close()
    assert cells == labels
    titles = [card.title for card in list(information_records(report))[1:]]
    assert titles == [
        "Pat Doe (New Member 2)",
        "Pat Doe (New Member 1)",
        "Pat Doe (New Member 2)",
        "Lee Roe (New Member)",
    ]
    assert first not in text and second not in text and other not in text
