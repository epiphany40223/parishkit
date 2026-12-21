"""Financial intent through real source, authenticated HTTP and restricted SQL."""

from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
from functools import partial
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError, transaction
from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.responses import submission
from parishkit.stewardship.responses.models import (
    ProposedChange,
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.source.models import SourceSnapshotPin
from parishkit.stewardship.web.presentation import parish_instant

from ..census_factory import member
from ..test_financial_answers import CHECK, OPTIONS, OTHER
from . import test_financial_source_postgresql as source_fixture
from .campaign_builders import change
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    post,
    respond,
)
from .role_grants import web_login
from .test_financial_source_postgresql import financial_source
from .test_ministry_responses_postgresql import revisit

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize(
    "modules",
    [
        ["financial"],
        ["census", "financial"],
        ["ministry", "financial"],
        ["census", "ministry", "financial"],
    ],
)
def test_financial_final_submit_revisit_and_replacement(
    response_service, live, modules
):
    """Every enabled combination saves exact annual totals, never source writes."""
    harness = response_service
    financial_source(harness, modules=modules, options=map(asdict, OPTIONS))
    if live:
        harness = activate_response_service(harness)
    with web_login():
        form = load_form(harness)
        financial = form["financial"]
        assert financial["pledge"]["amount"] == "1200.00"
        assert financial["contributions"]["amount"] == "100.00"
        assert financial["answers"]["annual_pledge"] == ""
        assert "9999.00" not in str(financial) and "8888.00" not in str(financial)
        answers = answers_for(form)
        answers["financial"] = {
            "annual_pledge": "1,234.5",
            "frequency": "monthly",
            "shares": {CHECK: "", OTHER: " Cafe\u0301 gift "},
        }
        first = respond(harness, form, answers)
        assert first.annual_pledge == Decimal("1234.50")
        assert first.answers["financial"] == {
            "annual_pledge": "1234.50",
            "frequency": "monthly",
            "shares": {CHECK: "", OTHER: "Café gift"},
            "cannot_give": False,
        }
        assert not ProposedChange.objects.exists()
        assert SubmissionReceiptOccurrence.objects.filter(submission=first).count() == 1
        form = revisit(harness)
        assert form["financial"]["answers"] == first.answers["financial"]
        assert form["financial"]["previously_submitted"]
        # Live and Testing (this rehearsal epoch) both report the last
        # submission, for the welcome page's banner.
        assert form["last_submitted_at"] == first.submitted_at.isoformat()
        assert form["last_submitted_display"] == parish_instant(
            first.submitted_at, first.family.campaign.active_configuration.timezone
        )
        answers = answers_for(form)
        answers["financial"] = {"annual_pledge": "0", "frequency": "", "shares": {}}
        second = respond(harness, form, answers)
        assert second.annual_pledge == Decimal("0.00")
        first.refresh_from_db()
        assert first.annual_pledge == Decimal("1234.50")
        assert second.family_version == 2
        second.family.refresh_from_db()
        assert second.family.effective_submission_id == (second.pk if live else None)


def test_incomplete_source_can_accept_intent_but_never_displays_zero(response_service):
    """A new pledge is independent of unavailable historical giving information."""
    financial_source(response_service, covered=False)
    with web_login():
        form = load_form(response_service)
        assert form["financial"]["pledge"] == {
            "available": False,
            "amount": None,
            "display": "Unavailable",
        }
        answers = answers_for(form)
        answers["financial"] = {"annual_pledge": "0", "frequency": "", "shares": {}}
        assert respond(response_service, form, answers).annual_pledge == 0


def test_a_financial_source_refresh_accepts_an_open_form(response_service):
    """A changed giving observation leaves the open form's pledge to count (#3371)."""
    harness = response_service
    financial_source(harness)
    form = load_form(harness)
    answers = answers_for(form)
    answers["financial"] = {"annual_pledge": "75", "frequency": "weekly", "shares": {}}
    financial_source(harness, empty=True)
    with web_login():
        response = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert response.status_code == 200, response.content
        assert Submission.objects.get().annual_pledge == Decimal("75.00")
        fresh = revisit(harness)
        assert fresh["financial"]["pledge"]["amount"] == "0.00"
        assert fresh["financial"]["answers"]["annual_pledge"] == "75.00"


def test_financial_insert_guard_independent_of_python(response_service, monkeypatch):
    """Bypassing only answer validation still cannot commit an invalid financial row."""
    harness = response_service
    financial_source(harness)
    form = load_form(harness)
    answers = answers_for(form)
    answers["financial"] = {"annual_pledge": "1", "frequency": "annual", "shares": {}}
    real = submission.validate_answers

    def forge(fault, *args, **kwargs):
        """Keep admission and all other owners real; corrupt only the normalized row."""
        result = deepcopy(real(*args, **kwargs))
        if fault == "frequency":
            result["financial"]["frequency"] = ""
        elif fault == "option":
            result["financial"]["shares"] = {OTHER: "private note"}
        elif fault == "missing":
            del result["financial"]
        else:
            result["financial"]["payment"] = "not allowed"
        return result

    # These rejected writes share the same unchanged baseline; each attempt has
    # its own rollback. Successful submissions and concurrent flows remain
    # independently initialized tests, not transactions nested around commits.
    for fault in ("frequency", "option", "missing", "extra"):
        with monkeypatch.context() as patch:
            patch.setattr(submission, "validate_answers", partial(forge, fault))
            with (
                web_login(),
                pytest.raises(IntegrityError, match="Financial") as rejected,
                transaction.atomic(),
            ):
                submission.submit_family(
                    harness.request,
                    harness.service,
                    baseline_id=UUID(form["baseline"]),
                    payload=answers,
                )
        assert rejected.value.__cause__.sqlstate == "23514", fault
        assert not Submission.objects.exists(), fault
        assert not SubmissionReceiptOccurrence.objects.exists(), fault
        assert not SourceSnapshotPin.objects.filter(
            parent_kind="submission"
        ).exists(), fault


def test_financial_derived_failure_rolls_back_then_can_retry(
    response_service, monkeypatch
):
    """Amount, JSON answers, pins and receipt occurrence share one transaction."""
    harness = response_service
    financial_source(harness)
    form = load_form(harness)
    answers = answers_for(form)
    answers["financial"] = {"annual_pledge": "1", "frequency": "annual", "shares": {}}

    def fail(*args):
        """Fail after inserting the response, before completing derived effects."""
        assert Submission.objects.get().annual_pledge == Decimal("1.00")
        raise RuntimeError("Synthetic derived failure")

    with monkeypatch.context() as patch, web_login():
        patch.setattr(submission, "derive_proposals", fail)
        with pytest.raises(RuntimeError, match="Synthetic derived failure"):
            submission.submit_family(
                harness.request,
                harness.service,
                baseline_id=UUID(form["baseline"]),
                payload=answers,
            )
    assert not Submission.objects.exists()
    assert not SubmissionReceiptOccurrence.objects.exists()
    assert not SourceSnapshotPin.objects.filter(parent_kind="submission").exists()
    assert respond(harness, form, answers).annual_pledge == Decimal("1.00")


def test_the_last_financial_submission_wins(response_service):
    """Two Family sessions each submit a pledge: the last one counts, whole, and
    the first response stays as history (#3371)."""
    harness = response_service
    financial_source(harness)
    harness = activate_response_service(harness)
    old_client = harness.client
    old_form = load_form(harness)
    old_answers = answers_for(old_form)
    old_answers["financial"] = {
        "annual_pledge": "100",
        "frequency": "weekly",
        "shares": {},
    }
    harness.client, response = login(harness.code)
    assert response.status_code == 302
    first_form = load_form(harness)
    first_answers = answers_for(first_form)
    first_answers["financial"] = {
        "annual_pledge": "200",
        "frequency": "annual",
        "shares": {},
    }
    with web_login():
        first = respond(harness, first_form, first_answers)
        response = post(
            old_client,
            "/family/submit",
            {"baseline": old_form["baseline"], "answers": old_answers},
        )
        assert response.status_code == 200, response.content
        last = Submission.objects.order_by("-family_version").first()
        assert (last.annual_pledge, last.prior_submission_id) == (100, first.pk)
        assert last.answers["financial"]["frequency"] == "weekly"
        assert Submission.objects.count() == 2
        first.refresh_from_db()
        assert first.annual_pledge == Decimal("200.00")


def test_all_terminal_members_keep_family_financial_intent(response_service):
    """Terminal requests remove only Member/Ministry fields, not the Family pledge."""
    harness = response_service
    financial_source(
        harness,
        modules=["census", "ministry", "financial"],
        options=map(asdict, OPTIONS),
        selected=(4,),
    )
    with web_login():
        form = load_form(harness)
        assert form["ministries"]["members"]["3"]["current"] == [4]
        answers = answers_for(form)
        answers["members"] = {
            key: {"moved_household": True, "confirmed": True}
            for key in answers["members"]
        }
        answers["financial"] = {
            "annual_pledge": "10",
            "frequency": "annual",
            "shares": {OTHER: "Gift"},
        }
        answers["ministries"] = {"members": {}, "proposed_members": {}}
        first = respond(harness, form, answers)
        form = revisit(harness)
        assert all(member["request"] for member in form["members"])
        assert form["financial"]["answers"] == first.answers["financial"]
        assert respond(harness, form, answers_for(form)).annual_pledge == Decimal(
            "10.00"
        )


@pytest.mark.parametrize("fault", ["scalar", "answer", "both"])
def test_sql_disabled_financial_boundary_rejects_injected_intent(
    response_service, monkeypatch, fault
):
    """Independent INSERT guards reject both JSON and scalar disabled-module paths."""
    harness = response_service
    form = load_form(harness)
    answers = answers_for(form)
    create = Submission.objects.create

    def forge(**values):
        """Keep Python validation intact but corrupt its final INSERT arguments."""
        if fault in {"scalar", "both"}:
            values["annual_pledge"] = Decimal("1.00")
        if fault in {"answer", "both"}:
            values["answers"] = deepcopy(values["answers"])
            values["answers"]["financial"] = {
                "annual_pledge": "1.00",
                "frequency": "annual",
                "shares": {},
            }
        return create(**values)

    monkeypatch.setattr(Submission.objects, "create", forge)
    with (
        web_login(),
        pytest.raises(IntegrityError, match="Submission|Disabled financial"),
        transaction.atomic(),
    ):
        submission.submit_family(
            harness.request,
            harness.service,
            baseline_id=UUID(form["baseline"]),
            payload=answers,
        )
    assert not Submission.objects.exists()
    assert not SubmissionReceiptOccurrence.objects.exists()
    assert not SourceSnapshotPin.objects.filter(parent_kind="submission").exists()


@pytest.mark.parametrize("proposed_count", [0, 1, 2])
def test_census_disabled_financial_wording_keeps_private_effective_count(
    response_service, proposed_count
):
    """Preserved census history supplies only a count, not disabled census details."""
    harness = response_service
    financial_source(harness, modules=["census", "financial"])
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"] = {
        key: {"moved_household": True, "confirmed": True} for key in answers["members"]
    }
    answers["proposed_members"] = {
        str(uuid4()): member() for _ in range(proposed_count)
    }
    answers["financial"] = {"annual_pledge": "0", "frequency": "", "shares": {}}
    respond(harness, form, answers)
    financial_source(harness, modules=["financial"])
    with web_login():
        for _ in range(2):
            form = revisit(harness)
            assert form["effective_member_count"] == proposed_count
            assert form["proposed_members"] == [] and form["new_member_fields"] == []
            assert all(
                row["request"] is None and row["fields"] == []
                for row in form["members"]
            )
            assert respond(harness, form, answers_for(form)).annual_pledge == 0


def test_a_parish_name_change_accepts_an_open_form(response_service):
    """A new name in a share label asks the Family nothing again (#3371); the next
    form has it."""
    harness = response_service
    financial_source(
        harness,
        options=[{"id": CHECK, "label": "{{ parish_name }} gift", "free_text": False}],
    )
    form = load_form(harness)
    answers = answers_for(form)
    answers["financial"] = {
        "annual_pledge": "0",
        "frequency": "",
        "shares": {CHECK: ""},
    }
    store = harness.service.store
    version = store.active()
    result = change(
        store,
        version,
        uuid4(),
        [
            {
                "operation": "update",
                "section": "parish",
                "id": version.document()["sections"]["parish"][0]["id"],
                "values": {"name": "Renamed Sample Parish"},
            }
        ],
    )
    assert result.state == "applied"
    with web_login():
        response = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert response.status_code == 200, response.content
        stored = Submission.objects.get()
        assert stored.annual_pledge == 0
        assert stored.answers["financial"]["shares"] == {CHECK: ""}
        fresh = revisit(harness)
        assert set(fresh["financial"]["options"][0]["labels"].values()) == {
            "Renamed Sample Parish gift"
        }


def test_new_giving_timestamp_without_value_changes_does_not_force_review(
    response_service,
):
    """An unchanged full refresh accepts with distinct reviewed/validation snapshots."""
    harness = response_service
    old, _ = financial_source(harness)
    form = load_form(harness)
    answers = answers_for(form)
    answers["financial"] = {"annual_pledge": "0", "frequency": "", "shares": {}}
    new, _ = financial_source(harness)
    assert old.pk != new.pk and old.started_at != new.started_at
    with web_login():
        result = respond(harness, form, answers)
        assert result.reviewed_source_id == old.pk
        assert result.validation_source_id == new.pk


@pytest.mark.parametrize("kind", ["moved_household", "deceased_status"])
def test_disabled_census_preserves_terminal_ministry_eligibility(
    response_service, monkeypatch, kind
):
    """Module toggles preserve private terminal intent in HTTP and independent SQL."""
    harness = response_service
    financial_source(
        harness, modules=["census", "ministry", "financial"], selected=(4,)
    )
    form = load_form(harness)
    ordinary = answers_for(form)["members"]["3"]
    answers = answers_for(form)
    answers["members"]["3"] = {kind: True, "confirmed": True}
    if kind == "deceased_status":
        answers["members"]["3"]["death_date"] = ""
    answers["ministries"]["members"] = {}
    answers["financial"] = {"annual_pledge": "10", "frequency": "annual", "shares": {}}
    respond(harness, form, answers)
    financial_source(harness, modules=["ministry", "financial"], selected=(4,))
    with web_login():
        for _ in range(2):
            form = revisit(harness)
            assert form["effective_member_count"] == 0
            assert form["members"][0]["request"] is None
            assert form["members"][0]["fields"] == []
            assert form["ministries"]["members"] == {}
            assert respond(harness, form, answers_for(form)).annual_pledge == 10
        form = revisit(harness)
        answers = answers_for(form)
        forged = deepcopy(answers)
        forged["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        late = post(
            harness.client,
            "/family/submit",
            {
                "baseline": form["baseline"],
                "answers": forged,
            },
        )
        # As from a form open since before Staff undid a mark (#3336): accepted
        # without the Member, whom the current form doesn't have (#3371).
        assert late.status_code == 200, late.content
        assert len(late.json()["recap"]["notes"]) == 1
        stored = Submission.objects.order_by("-family_version").first().answers
        assert stored["ministries"]["members"] == {}
        form = revisit(harness)
        answers = answers_for(form)
        assert form["ministries"]["members"] == {}
        assert Submission.objects.count() == 4
        real = submission.validate_answers

        def forge(*args, **kwargs):
            """Bypass only Python validation; the real INSERT must still reject it."""
            result = deepcopy(real(*args, **kwargs))
            result["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
            return result

        with monkeypatch.context() as patch:
            patch.setattr(submission, "validate_answers", forge)
            with (
                pytest.raises(IntegrityError, match="Ministry identities"),
                transaction.atomic(),
            ):
                submission.submit_family(
                    harness.request,
                    harness.service,
                    baseline_id=UUID(form["baseline"]),
                    payload=answers,
                )
        assert Submission.objects.count() == 4
        assert SubmissionReceiptOccurrence.objects.count() == 4
    financial_source(
        harness, modules=["census", "ministry", "financial"], selected=(4,)
    )
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["members"]["3"] = ordinary
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        result = respond(harness, form, answers)
        assert result.answers["ministries"]["members"]["3"]["leave"] == [4]


@pytest.mark.parametrize(
    "execution",
    [
        "pending",
        "cancelled",
        "published",
        "resolved_upstream",
        "resolved_external",
    ],
)
@pytest.mark.usefixtures("earlier_rule")
def test_closed_terminal_history_and_mixed_household_ministry_agree(
    response_service, monkeypatch, execution
):
    """Newest census intent and closed outcomes agree across Python and SQL."""
    original_source = source_fixture.response_source

    def two_members():
        """One unaffected Member must remain required beside the terminal Member."""
        data = original_source()
        data.members[8] = data.members[3] | {
            "memberDUID": 8,
            "firstName": "Second",
            "memberType": "Spouse",
        }
        return data

    monkeypatch.setattr(source_fixture, "response_source", two_members)
    harness = response_service
    financial_source(
        harness, modules=["census", "ministry", "financial"], selected=(4,)
    )
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"]["3"] = {"moved_household": True, "confirmed": True}
    del answers["ministries"]["members"]["3"]
    answers["financial"] = {"annual_pledge": "0", "frequency": "", "shares": {}}
    first = respond(harness, form, answers)
    form = revisit(harness)
    latest = respond(harness, form, answers_for(form))
    predecessor = ProposedChange.objects.get(submission=first)
    successor = ProposedChange.objects.get(submission=latest)
    # Supersession requires a newer exact successor; a latest proposal cannot
    # simply be assigned that state without violating the history constraint.
    assert predecessor.execution == "superseded"
    assert predecessor.superseded_by_id == successor.pk
    with work_transaction():
        ProposedChange.objects.filter(submission=latest).update(
            execution=execution,
            version=F("version") + 1,
        )
    financial_source(harness, modules=["ministry", "financial"], selected=(4,))
    # That refresh finds ParishSoft doesn't hold an Updated in ParishSoft
    # change, so it is a Conflict, open again (#1749), as a live one is; a
    # refresh checks the rehearsal's changes too (#3151).
    successor.refresh_from_db()
    assert successor.execution == (
        "conflict" if execution == "published" else execution
    )
    with web_login():
        for _ in range(2):
            form = revisit(harness)
            still_open = execution in ("pending", "published")
            expected = {"8"} if still_open else {"3", "8"}
            assert set(form["ministries"]["members"]) == expected
            assert form["effective_member_count"] == len(expected)
            answers = answers_for(form)
            omitted = deepcopy(answers)
            del omitted["ministries"]["members"]["8"]
            rejected = post(
                harness.client,
                "/family/submit",
                {
                    "baseline": form["baseline"],
                    "answers": omitted,
                },
            )
            assert rejected.status_code == 422, rejected.content
            answers["ministries"]["members"]["8"]["join"] = [4]
            assert respond(harness, form, answers).annual_pledge == 0
