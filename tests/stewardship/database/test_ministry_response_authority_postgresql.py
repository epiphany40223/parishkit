"""Exact-role SQL independently rejects forged and incomplete Ministry effects."""

from copy import deepcopy
from functools import partial
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError, transaction
from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses import submission
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import member
from .response_builders import answers_for, configure, respond, start
from .role_grants import web_login
from .task_logins import task_login
from .test_ministry_responses_postgresql import revisit

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "setup_fault,faults",
    [
        (
            "common",
            (
                "current_join",
                "noncurrent_leave",
                "unknown_ministry",
                "foreign_member",
                "duplicate",
                "boolean_id",
                "string_id",
                "extra_group",
                "missing_member",
                "disabled_census",
                "proposed_without_census",
            ),
        ),
        ("unselected_ministry", ("unselected_ministry",)),
        ("proposed_leave", ("proposed_leave",)),
    ],
    ids=[
        "common-fixture",
        "unselected-ministry",
        "proposed-member",
    ],
)
def test_sql_revalidates_complete_ministry_aggregate(
    response_service, monkeypatch, setup_fault, faults
):
    """Bypass only Python answer validation; SQL still owns the admitted boundary."""
    # Only the common invalid-input cases share setup. Cases with different
    # configuration/census prerequisites retain independent fixture instances.
    harness = response_service
    form = start(harness, census=setup_fault == "proposed_leave")
    if setup_fault == "unselected_ministry":
        configure(harness, census=False, selected=(4,))
        from .response_builders import load_form

        form = load_form(harness)
    answers = answers_for(form)
    proposed_id = str(uuid4())
    if setup_fault == "proposed_leave":
        answers["proposed_members"][proposed_id] = member()
        answers["ministries"]["proposed_members"][proposed_id] = {"join": []}
    real = submission.validate_answers

    def forge(fault, *args, **kwargs):
        """Alter a normalized aggregate, not source/configuration or SQL guards."""
        result = deepcopy(real(*args, **kwargs))
        choices = result["ministries"]["members"]["3"]
        if fault == "current_join":
            choices["join"] = [4]
        elif fault == "noncurrent_leave":
            choices["leave"] = [9]
        elif fault == "unknown_ministry":
            choices["join"] = [999]
        elif fault == "unselected_ministry":
            choices["join"] = [9]
        elif fault == "proposed_leave":
            result["ministries"]["proposed_members"][proposed_id]["leave"] = [4]
        elif fault == "foreign_member":
            result["ministries"]["members"]["999"] = choices
        elif fault == "duplicate":
            choices["join"] = [9, 9]
        elif fault == "boolean_id":
            choices["join"] = [True]
        elif fault == "string_id":
            choices["join"] = ["9"]
        elif fault == "extra_group":
            result["ministries"]["private_unexpected"] = {}
        elif fault == "missing_member":
            result["ministries"]["members"] = {}
        elif fault == "disabled_census":
            result["members"]["3"] = {"first_name": "Forbidden census write"}
        else:
            result["proposed_members"] = {"new": {"first_name": "Unscoped"}}
        return result

    with monkeypatch.context() as patch:
        for fault in faults:
            patch.setattr(submission, "validate_answers", partial(forge, fault))
            # A genuine independent transaction per attempted write preserves
            # deferred SQL checks. Only the expensive initial campaign is reused.
            try:
                with web_login(), transaction.atomic():
                    submission.submit_family(
                        harness.request,
                        harness.service,
                        baseline_id=UUID(form["baseline"]),
                        payload=answers,
                    )
            except IntegrityError:
                pass
            except Exception as error:
                error.add_note(f"Ministry aggregate fault: {fault}")
                raise
            else:
                # Stop here: a committed bad write invalidates the shared
                # baseline, so continuing would report misleading later errors.
                pytest.fail(f"{fault}: SQL accepted a forged ministry aggregate")
            assert not Submission.objects.exists(), fault
            assert not MinistryRequest.objects.exists(), fault
    # Successful unchanged submission proves a prior failed case did not poison
    # the shared baseline/session and that these were not generic admission errors.
    with web_login():
        accepted = submission.submit_family(
            harness.request,
            harness.service,
            baseline_id=UUID(form["baseline"]),
            payload=answers,
        )
    assert Submission.objects.get().pk == accepted.submission.pk


def test_web_cannot_cancel_outside_new_final_submission(response_service):
    """Knowing a request UUID and taking common locks do not confer workflow rights."""
    harness = response_service
    form = start(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"]["join"] = [9]
    respond(harness, form, answers)
    row = MinistryRequest.objects.get()
    with web_login(), pytest.raises(IntegrityError), work_transaction():
        MinistryRequest.objects.filter(pk=row.pk).update(
            state="cancelled", version=F("version") + 1
        )
    row.refresh_from_db()
    assert row.state == "new"


@pytest.mark.parametrize("gap", ["entered", "census off", "census back on"])
def test_only_a_form_with_the_new_member_can_remove_them(response_service, gap):
    """A response without a New Member ends their request only if its form showed
    them: not once Staff entered them, nor while the census is not asked. After such
    a gap the form shows them again."""
    harness = response_service
    form = start(harness)
    identifier = str(uuid4())
    answers = answers_for(form)
    answers["proposed_members"][identifier] = member()
    answers["ministries"]["proposed_members"][identifier] = {"join": [9]}
    respond(harness, form, answers)
    if gap == "entered":
        with work_transaction():
            ProposedChange.objects.filter(field="new_member").update(
                execution="resolved_external", version=F("version") + 1
            )
    else:
        configure(harness, census=False)
    if gap == "census back on":
        form = revisit(harness)
        respond(harness, form, answers_for(form))
        configure(harness)
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        back = {identifier: {"join": [9]}} if gap == "census back on" else {}
        assert answers["ministries"]["proposed_members"] == back
        answers["proposed_members"] = {}
        answers["ministries"]["proposed_members"] = {}
        respond(harness, form, answers)
        form = revisit(harness)
        respond(harness, form, answers_for(form))
    row = MinistryRequest.objects.get()
    assert row.state == ("cancelled" if gap == "census back on" else "new")


def test_worker_cannot_manufacture_roster_resolution_without_source_fence(
    response_service,
):
    """An existing pin is insufficient without owned current roster proof."""
    harness = response_service
    form = start(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"]["join"] = [9]
    respond(harness, form, answers)
    row = MinistryRequest.objects.get()
    with (
        task_login(ServiceRole.WORKER, exact=True),
        pytest.raises(IntegrityError),
        work_transaction(),
    ):
        MinistryRequest.objects.filter(pk=row.pk).update(
            state="resolved",
            outcome="joined",
            resolution_source_id=harness.snapshot.pk,
            resolved_at=row.created_at,
            version=F("version") + 1,
        )
    row.refresh_from_db()
    assert row.state == "new"
