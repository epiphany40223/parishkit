"""Final Submit commits one complete response and all local effects, or nothing."""

import pytest
from django.db import IntegrityError, connection, transaction

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilySession
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.models import CampaignFactRebuildDemand
from parishkit.stewardship.responses.answers import InvalidAnswers
from parishkit.stewardship.responses.baselines import (
    FamilyAdmissionDenied,
    issue_baseline,
)
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    ProposedChange,
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.responses.submission import submit_family
from parishkit.stewardship.source.models import SourceSnapshotPin

from ..census_factory import household
from .response_builders import response_source
from .source_builders import prepare, promote

pytestmark = pytest.mark.django_db(transaction=True)


def form_and_answers(harness):
    """Use the actual authorized field projection as a browser would receive it."""
    form = issue_baseline(harness.request, harness.service)
    members = {}
    from parishkit.stewardship.responses.census import form_address
    from parishkit.stewardship.responses.member_census import (
        MEMBER_FIELDS,
        browser_value,
    )

    family = household()
    definitions = {field.name: field for field in MEMBER_FIELDS}
    for field in form.inputs.fields:
        if field.field == "home_address":
            family["home_address"] = form_address(field.source.value)
        if field.field == "email_opt_out":
            family["email_opt_out"] = field.source.value
        if field.entity == "member" and field.field in definitions:
            members.setdefault(str(field.identity), {})[field.field] = browser_value(
                definitions[field.field], field.source
            )
    return form, {
        "family": family,
        "members": members,
        "proposed_members": {},
        "ministries": {},
        "additional_information": "",
    }


def submit(harness, form, answers):
    """Exercise the final owner without bypassing its session or source checks."""
    return submit_family(
        harness.request, harness.service, baseline_id=form.baseline.pk, payload=answers
    )


def test_no_change_test_submission_is_complete_and_isolated(response_service):
    form, answers = form_and_answers(response_service)
    result = submit(response_service, form, answers)
    row = result.submission
    assert row is not None and result.refreshed is None
    assert row.mode == "test" and row.family_version == row.campaign_sequence == 1
    assert row.answers["members"] == {
        "3": {
            field.field: field.source.value
            for field in form.inputs.fields
            if field.entity == "member" and field.field in answers["members"]["3"]
        }
    }
    assert (
        row.reviewed_source_id
        == row.validation_source_id
        == response_service.snapshot.pk
    )
    assert row.submitted_on == response_service.campaign.active_configuration.start_date
    assert not ProposedChange.objects.exists()
    assert not AdditionalInformationItem.objects.exists()
    assert not CampaignFactRebuildDemand.objects.exists()
    assert (
        row.family.first_live_submission_id is None
        and row.family.effective_submission_id is None
    )
    assert (
        SubmissionReceiptOccurrence.objects.get(submission=row).disposition == "queued"
    )
    assert (
        FamilySession.objects.get(pk=form.baseline.family_session_id).revoked_at
        is not None
    )
    form.baseline.refresh_from_db()
    assert form.baseline.state == "submitted"
    assert not SourceSnapshotPin.objects.filter(
        parent_kind="form_baseline", parent_id=form.baseline.pk
    ).exists()
    assert SourceSnapshotPin.objects.filter(
        parent_kind="submission", parent_id=row.pk, snapshot_id=row.reviewed_source_id
    ).exists()
    event = AuditEvent.objects.get(event_type="family_test_submission")
    assert event.actor_id is None and event.subject_id is None


def test_changed_response_derives_its_proposal_and_request_in_test(response_service):
    form, answers = form_and_answers(response_service)
    answers["members"]["3"]["first_name"] = "Changed"
    answers["additional_information"] = "Disposable test text"
    row = submit(response_service, form, answers).submission
    proposal = ProposedChange.objects.get()
    assert proposal.submission_id == row.pk
    assert proposal.field == "first_name" and proposal.entity_key == "3"
    assert proposal.baseline_value == "Member" and proposal.submitted_value == "Changed"
    assert proposal.current_value == "Member" and proposal.handling == "api"
    assert proposal.decision == "unreviewed" and proposal.execution == "pending"
    # A Testing response makes its request too, since staff review both (#3151).
    item = AdditionalInformationItem.objects.get()
    assert (item.submission_id, item.text) == (row.pk, "Disposable test text")
    assert item.disposition == "current_actionable" and not item.follow_up_needed


def test_stale_tab_sending_retired_testing_ack_must_reload(response_service):
    """#243 retired the Testing checkbox; an old tab's extra key stores nothing."""
    form, answers = form_and_answers(response_service)
    answers["testing_acknowledged"] = True
    with pytest.raises(InvalidAnswers):
        submit(response_service, form, answers)
    assert not Submission.objects.exists()
    assert (
        FamilySession.objects.get(pk=form.baseline.family_session_id).revoked_at is None
    )


def test_failure_after_inserting_response_and_pins_rolls_back_and_can_retry(
    response_service, monkeypatch
):
    from parishkit.stewardship.responses import submission

    form, answers = form_and_answers(response_service)

    def fail(*args):
        """Simulate a local derived owner failing after history/pins were inserted."""
        assert Submission.objects.count() == 1
        raise RuntimeError("Synthetic downstream failure")

    with monkeypatch.context() as patch:
        patch.setattr(submission, "derive_proposals", fail)
        with pytest.raises(RuntimeError, match="Synthetic downstream"):
            submit(response_service, form, answers)
    assert not Submission.objects.exists()
    assert not SubmissionReceiptOccurrence.objects.exists()
    assert not SourceSnapshotPin.objects.filter(parent_kind="submission").exists()
    form.baseline.refresh_from_db()
    assert form.baseline.state == "open"
    assert submit(response_service, form, answers).submission is not None


def test_relevant_refresh_accepts_the_family_change_over_it(response_service):
    """A form open across a relevant refresh is accepted, not refused (#3371).

    The Family changed the name ParishSoft changed too: its answer is the latest,
    so it counts. The response is checked against a fresh baseline, which
    replaces the open one.
    """
    form, answers = form_and_answers(response_service)
    answers["members"]["3"]["first_name"] = "Family edit"
    data = response_source()
    data.members[3]["firstName"] = "Updated source"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, response_service.campaign, response_service.rings)
    result = submit(response_service, form, answers)
    row = result.submission
    assert row is not None and result.refreshed is None
    assert row.answers["members"]["3"]["first_name"] == "Family edit"
    proposal = ProposedChange.objects.get()
    assert (proposal.field, proposal.submitted_value) == ("first_name", "Family edit")
    assert proposal.current_value == "Updated source"
    assert row.reviewed_source_id == row.validation_source_id == snapshot.pk
    assert row.baseline_id != form.baseline.pk
    form.baseline.refresh_from_db()
    assert form.baseline.state == "replaced"
    row.baseline.refresh_from_db()
    assert row.baseline.state == "submitted"


def test_double_submit_cannot_reuse_revoked_session_or_baseline(response_service):
    form, answers = form_and_answers(response_service)
    submit(response_service, form, answers)
    with pytest.raises(FamilyAdmissionDenied):
        submit(response_service, form, answers)
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 1
    )


def test_raw_sql_cannot_rewrite_submission_history(response_service):
    form, answers = form_and_answers(response_service)
    row = submit(response_service, form, answers).submission
    with (
        pytest.raises(IntegrityError, match="immutable"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "UPDATE stewardship_submission SET answers='{}'::jsonb WHERE id=%s",
            [row.pk],
        )
    with (
        pytest.raises(IntegrityError, match="immutable"),
        work_transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute("DELETE FROM stewardship_submission WHERE id=%s", [row.pk])


def test_final_submit_runs_with_restricted_web_grants(response_service):
    from .role_grants import web_login

    with web_login():
        form, answers = form_and_answers(response_service)
        answers["members"]["3"]["first_name"] = "Updated"
        assert submit(response_service, form, answers).submission is not None


@pytest.mark.parametrize("restricted", [False, True])
def test_live_submission_commits_selectors_followup_receipt_and_fact_demand(
    live_response_service, restricted
):
    from contextlib import nullcontext

    from .role_grants import web_login

    harness = live_response_service
    with web_login() if restricted else nullcontext():
        form, answers = form_and_answers(harness)
        answers["additional_information"] = "Please call this household."
        row = submit(harness, form, answers).submission
        assert row.mode == "live"
        row.family.refresh_from_db()
        assert (
            row.family.first_live_submission_id
            == row.family.effective_submission_id
            == row.pk
        )
        assert (
            AdditionalInformationItem.objects.get(submission=row).text
            == answers["additional_information"]
        )
        assert set(
            CampaignFactRebuildDemand.objects.values_list(
                "population_scope", "requested_submission_watermark"
            )
        ) == {("historical", 1), ("current", 1)}
        assert (
            AuditEvent.objects.get(event_type="family_submission").subject_id == row.pk
        )
