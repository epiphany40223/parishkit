"""Pledges, Additional information, Limitations and Ministry requests
through ``pk-admin get``/``post`` (#2780).

#2780 retires ``report pledges``, ``export pledges``, ``pledges decide``,
``information list``, ``information decide``, ``limitations decide`` and
the ``followup`` commands: each is a review worklist page, a request's own
page or a download, which the generic interface (#2779) reaches as drawn.
Each worklist row's decisions are a complete form of its own (AUTO-R-016),
Edit's and the bulk bar's forms hold their decision fields, and a request
page's follow-up form, roster tick and its undo are postable as drawn,
with the contact time's zone drawn on the server. Every one of these pages
shows personal data, so each is read and posted only with ``--out``.
Process admission is replaced by the test's own Django assembly;
everything after it is real.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

from decimal import Decimal

import pytest

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.reports.pledge_models import PledgeReview
from parishkit.stewardship.responses.limitation_review import answer_id
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    AdditionalInformationRevision,
    LimitationReview,
)
from parishkit.stewardship.workflows.models import (
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)

from .admin_cli_helpers.followup import with_roles
from .admin_cli_helpers.generic import form, from_browser, out
from .auth_builders import signed_in
from .response_builders import activate_response_service, start
from .test_information_limitation_review_postgresql import submit_everyone
from .test_ministry_followup_postgresql import edit, member_gone, requests
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide, withdraw_leave
from .test_pledge_review_postgresql import pledged, state
from .test_policy_postgresql import user
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)


def requested(harness):
    """A Family's live Additional information request."""
    return AdditionalInformationItem.objects.get(
        submission=respond(harness, "Please call our household")
    )


def everyone(response_service):
    """A live response in which a Member, a proposed Member and the Family
    give their limitation; the three answers' item ids."""
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    response, added = submit_everyone(harness)
    duid = FamilyCampaign.objects.get(pk=response.family_id).family_duid
    return harness, [
        answer_id(duid, "member", "3"),
        answer_id(duid, "proposed_member", added),
        answer_id(duid, "family"),
    ]


def read(run, secret, route, **arguments):
    """One page read with ``--out``: its document."""
    argv = [f"{name}={value}" for name, value in arguments.items()]
    code, document, summary = out(run, "get", route, *argv, secret=secret)
    assert code == 0, summary
    return document


def posted(run, secret, document, form_id, *fields):
    """Post a saved page's form with ``--out -``: (exit, document, summary)."""
    return out(
        run,
        "post",
        "--from",
        run.save(document, "page"),
        "--form",
        form_id,
        *fields,
        secret=secret,
    )


def audited():
    """The outcome word of each post's audit event, oldest first."""
    events = AuditEvent.objects.filter(event_type="admin_cmd_post")
    return [
        event.auditcontext.context["outcome"] for event in events.order_by("created_at")
    ]


def offered(found):
    """The decisions a row's own form offers."""
    return {item["value"] for item in found["submitters"]}


def downloaded(run, secret, document):
    """A saved page's ``table-export`` posted as CSV: (exit, bytes, stderr)."""
    return run.raw(
        "post",
        "--from",
        run.save(document, "export"),
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        "--out",
        "-",
        secret=secret,
    )


def test_pledges_are_decided_edited_and_downloaded(
    response_service, google, monkeypatch, tmp_path
):
    """Pledges: a row's own form accepts and marks Entered by hand, Edit's
    form records the reviewer's amount and frequency, Back to review of the
    mark needs its note, and the download is the page's file."""
    harness, submission = pledged(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    page = read(run, secret, "pledges_to_enter")
    row = form(page, f"pledges-decide-{submission.pk}")
    assert row["hidden"]["item"] == str(submission.pk)
    assert offered(row) == {"accept", "ignore"}
    code, _, summary = posted(run, secret, page, row["id"], "--submit", "decide=accept")
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert state(harness, submission).stage == "to_enter_by_hand"

    # Back to review, then Edit with the reviewer's values.
    page = read(run, secret, "pledges_to_enter")
    code, _, summary = posted(
        run, secret, page, "table-filters", "stage=to_enter_by_hand"
    )
    page = _
    row = form(page, f"pledges-decide-{submission.pk}")
    assert {"back_to_review", "entered_by_hand"} <= offered(row)
    code, page, summary = posted(
        run, secret, page, row["id"], "--submit", "decide=back_to_review"
    )
    assert code == 0, summary
    page = read(run, secret, "pledges_to_enter")
    edit_form = form(page, f"pledges-edit-{submission.pk}")
    assert edit_form["hidden"]["decide"] == "edit"
    code, _, summary = posted(
        run,
        secret,
        page,
        edit_form["id"],
        "value_amount=1,300",
        "value_frequency=quarterly",
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    edited = PledgeReview.objects.order_by("-sequence").first()
    assert (edited.reviewed_annual_pledge, edited.reviewed_frequency) == (
        Decimal("1300.00"),
        "quarterly",
    )

    # Entered by hand, then its undo, which the page refuses without a note.
    code, page, summary = posted(
        run,
        secret,
        read(run, secret, "pledges_to_enter"),
        "table-filters",
        "stage=all",
    )
    code, page, summary = posted(
        run,
        secret,
        page,
        f"pledges-decide-{submission.pk}",
        "--submit",
        "decide=entered_by_hand",
    )
    assert code == 0, summary
    assert state(harness, submission).stage == "entered_by_hand"
    undo = form(page, f"pledges-decide-{submission.pk}")
    code, _, summary = posted(
        run, secret, page, undo["id"], "--submit", "decide=back_to_review"
    )
    assert code == 1 and summary["outcome"]["result"] == "invalid", summary
    code, _, summary = posted(
        run, secret, page, undo["id"], "--submit", "decide=back_to_review", "note=Undo"
    )
    assert code == 0, summary
    assert state(harness, submission).stage == "to_enter_by_hand"

    # The download is the list the filters show: every stage here.
    code, page, summary = posted(
        run,
        secret,
        read(run, secret, "pledges_to_enter"),
        "table-filters",
        "stage=all",
    )
    code, body, err = downloaded(run, secret, page)
    assert code == 0, err
    assert body.count(b"\r\n") == 2 and b"To enter by hand" in body


def test_additional_information_is_decided_and_its_request_read(
    live_response_service, google, monkeypatch, tmp_path
):
    """The Additional information worklist: a request's row accepts, then
    Handled and its undo with a note; the request's own page reads it."""
    item = requested(live_response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    page = read(run, secret, "information_queue")
    row = form(page, f"information-decide-{item.pk}")
    assert offered(row) == {"accept", "ignore"}
    code, page, summary = posted(
        run, secret, page, row["id"], "--submit", "decide=accept", "note=Calling"
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert AdditionalInformationRevision.objects.count() == 1
    code, page, summary = posted(run, secret, page, "table-filters", "stage=all")
    row = form(page, f"information-decide-{item.pk}")
    assert "handled" in offered(row)
    code, page, summary = posted(
        run, secret, page, row["id"], "--submit", "decide=handled"
    )
    assert code == 0, summary
    undo = form(page, f"information-decide-{item.pk}")
    code, _, summary = posted(
        run, secret, page, undo["id"], "--submit", "decide=back_to_review"
    )
    assert code == 1, summary
    code, _, summary = posted(
        run,
        secret,
        page,
        undo["id"],
        "--submit",
        "decide=back_to_review",
        "note=Not yet",
    )
    assert code == 0, summary
    assert AdditionalInformationRevision.objects.count() == 3
    document = read(run, secret, "information_item", item_id=item.pk)
    assert document["page"]["name"] == "information_item"
    # The request's words are the page's text, read with --text.
    code, text, err = run.raw(
        "get",
        "information_item",
        f"item_id={item.pk}",
        "--text",
        "--out",
        "-",
        secret=secret,
    )
    assert code == 0 and b"Please call our household" in text, err


def test_limitations_are_decided_in_bulk_and_by_row(
    response_service, google, monkeypatch, tmp_path
):
    """Limitations: the bulk bar's form accepts every answer at the version
    its row shows, all or none; a row's own form marks one Handled."""
    _, answers = everyone(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    page = read(run, secret, "limitations_report")
    code, _, summary = posted(
        run,
        secret,
        page,
        "limitations-bulk",
        "bulk=accept",
        *(f"item={answer}:0" for answer in answers),
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert LimitationReview.objects.count() == 3
    code, page, summary = posted(
        run,
        secret,
        read(run, secret, "limitations_report"),
        "table-filters",
        "stage=all",
    )
    row = form(page, f"limitations-decide-{answers[0]}")
    assert "handled" in offered(row)
    code, _, summary = posted(
        run, secret, page, row["id"], "--submit", "decide=handled"
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert LimitationReview.objects.count() == 4


def test_ministry_requests_their_follow_up_and_roster_tick(
    response_service, google, monkeypatch, tmp_path
):
    """Ministry requests: a request's row accepts; its own page's follow-up
    form records a contact attempt in the zone the server drew; the roster
    tick marks a resolved join entered by hand, and its undo, posted as
    drawn, needs its note."""
    harness = setup(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    join, leave = requests()
    page = read(run, secret, "ministry_report")
    row = form(page, f"requests-decide-{leave.pk}")
    assert "accept" in offered(row)
    code, _, summary = posted(run, secret, page, row["id"], "--submit", "decide=accept")
    assert code == 0 and summary["outcome"]["result"] == "saved", summary

    item = read(run, secret, "ministry_followup_item", request_id=join.pk)
    followup = form(item, "followup-form")
    assert followup["target"]["page"] == "ministry_followup_update"
    assert followup["hidden"]["contact_zone"]
    revisions = MinistryWorkflowRevision.objects.count()
    code, _, summary = out(
        run,
        "post",
        "--from",
        run.save(item, "item"),
        "--form",
        "followup-form",
        "--submit",
        "then=save",
        "state=in_progress",
        "contact_channel=phone",
        "contact_date=2000-01-02",
        "contact_time=9:30 AM",
        "notes=Left a message",
        secret=secret,
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert MinistryWorkflowRevision.objects.count() == revisions + 1
    latest = MinistryWorkflowRevision.objects.order_by("-created_at").first()
    assert latest.contact_channel == "phone" and latest.contact_at is not None

    # Resolved as joined, the request is to enter by hand: its tick.
    join.refresh_from_db()
    edit(
        harness, user("admin@example.org").pk, join, state="resolved", outcome="joined"
    )
    item = read(run, secret, "ministry_followup_item", request_id=join.pk)
    code, item, summary = posted(run, secret, item, "followup-roster-mark")
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert MinistryRosterEntry.objects.filter(request=join, entered=True).exists()
    item = read(run, secret, "ministry_followup_item", request_id=join.pk)
    clear = form(item, "followup-roster-clear")
    assert clear["hidden"]["entered"] == "no"
    code, _, summary = posted(run, secret, item, "followup-roster-clear")
    assert code == 1, summary
    code, _, summary = posted(run, secret, item, "followup-roster-clear", "note=Typo")
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    latest = MinistryRosterEntry.objects.filter(request=join).order_by("-sequence")
    assert not latest.first().entered


def test_a_saved_page_does_not_undo_a_colleagues_mark(
    response_service, google, monkeypatch, tmp_path
):
    """A page saved at To enter by hand holds that stage in its row's form
    (#3752). Once a colleague marked the request, its Back to review records
    nothing, with a note or without, and the command says why (#3836)."""
    harness = setup(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    staff = actor(harness, {"staff"}, ())
    join, _ = requests()
    decide(harness, staff, "accept", join)
    page = read(run, secret, "ministry_report")
    _, page, _ = posted(run, secret, page, "table-filters", "stage=to_enter_by_hand")
    row = form(page, f"requests-decide-{join.pk}")
    assert row["hidden"]["seen_stage"] == "to_enter_by_hand"
    decide(harness, staff, "entered_by_hand", join)
    undo = ("--submit", "decide=back_to_review")
    for note in ((), ("note=Wrong Ministry",)):
        code, answer, summary = posted(run, secret, page, row["id"], *undo, *note)
        # A refusal under --out writes no document; the summary has the reason.
        assert code == 1 and answer is None, summary
        assert summary["outcome"]["result"] == "refused", summary
        assert summary["error"]["code"] == "stale_version", summary
        assert summary["error"]["reason"] == "stale_version", summary
        assert "changed since it was read" in summary["error"]["message"], summary
        assert audited()[-1] == "denied"
    assert MinistryRosterEntry.objects.filter(request=join).count() == 1
    assert MinistryWorkflowRevision.objects.filter(request=join).count() == 1


def test_a_stale_bulk_post_records_nothing_and_a_repeat_is_saved(
    response_service, google, monkeypatch, tmp_path
):
    """One request a colleague decided first refuses the whole bulk post. A row's
    decision that was recorded, posted again after its Member left ParishSoft,
    reads as saved and not as refused (#3836)."""
    harness = setup(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    join, leave = requests()
    page = read(run, secret, "ministry_report")
    decide(harness, actor(harness, {"staff"}, ()), "accept", join)
    items = [f"item={target.pk}:1:to_review" for target in (join, leave)]
    code, answer, summary = posted(
        run, secret, page, "requests-bulk", "bulk=ignore", *items
    )
    assert code == 1 and answer is None, summary
    assert summary["outcome"]["result"] == "refused", summary
    assert summary["error"]["reason"] == "stale_version", summary
    assert audited()[-1] == "denied"
    assert not MinistryWorkflowRevision.objects.filter(request=leave).exists()

    accept = (f"requests-decide-{leave.pk}", "--submit", "decide=accept")
    code, _, summary = posted(run, secret, page, *accept)
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    member_gone(harness, "missing")
    code, _, summary = posted(run, secret, page, *accept)
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert audited()[-1] == "succeeded"
    assert MinistryWorkflowRevision.objects.filter(request=leave).count() == 1


def test_an_edited_request_is_read_under_its_edit(
    response_service, google, monkeypatch, tmp_path
):
    """A request's page reads an edited request under its Ministry in force
    (#2331; moved from the retired ``followup show`` and ``update`` tests).
    Staff edit the Food pantry (9) join into Choir (4): the decided
    request's page names Choir and offers no follow-up save, and Food
    pantry's leader is refused it as an unknown request."""
    harness = setup(response_service)
    signed_in()
    join = withdraw_leave(harness)
    staff = actor(harness, {"staff"}, ())
    decide(harness, staff, "edit", join, fields={"value": ["4"]})
    run, secret = from_browser(monkeypatch, tmp_path)
    item = read(run, secret, "ministry_followup_item", request_id=join.pk)
    assert "followup-form" not in {found["id"] for found in item["forms"]}
    code, text, err = run.raw(
        "get",
        "ministry_followup_item",
        f"request_id={join.pk}",
        "--text",
        "--out",
        "-",
        secret=secret,
    )
    assert code == 0 and b"into Choir" in text, err
    with monkeypatch.context() as patch:
        with_roles(patch, {"ministry_leader"}, frozenset({9}))
        code, document, summary = out(
            run, "get", "ministry_followup_item", f"request_id={join.pk}", secret=secret
        )
    assert code == 1 and document is None, summary
    assert summary["error"]["code"] in {"denied", "not_available"}


def test_additional_information_s_export_pane_requests_its_export(
    live_response_service, google, monkeypatch, tmp_path
):
    """The worklist's export pane, posted with a format, requests the
    Additional information export of the view the page shows, its Stage
    as the stored follow-up choices (#1735), with the workflow history when
    ticked (#2780 retired ``export information``, whose submitted-date
    filters no page offers)."""
    from parishkit.stewardship.reports.export_models import ExportRequest
    from parishkit.stewardship.reports.information_worklist import WorklistQuery

    requested(live_response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    code, page, summary = posted(
        run,
        secret,
        read(run, secret, "information_queue"),
        "table-filters",
        "stage=to_review",
    )
    assert code == 0, summary
    code, landed, summary = posted(
        run, secret, page, "table-export", "--submit", "format=csv", "history=yes"
    )
    assert code == 0 and landed["page"]["name"] == "report_export", summary
    [export] = ExportRequest.objects.all()
    assert (export.report, export.format) == ("additional_information", "csv")
    # What the pane posts for To review, the Stage its one request is in
    # (an empty view offers no export, #3427).
    values = WorklistQuery.parse({"stage": "to_review"}).export_values("")
    filters = export.parameters["filters"]
    for name in ("disposition", "needed", "completed"):
        assert filters[name] == values[name], (name, filters)
    assert export.parameters["history"] is True
