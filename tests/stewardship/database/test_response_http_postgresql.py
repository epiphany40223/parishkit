"""Real CSRF/session HTTP entry, final submission and safe revisit projection."""

from contextlib import nullcontext
from copy import copy, deepcopy
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.web.presentation import parish_instant

from .campaign_builders import campaign_clock
from .campaign_builders import change as change_configuration
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    post,
    response_source,
    revisit,
    schedule_production,
)
from .role_grants import web_login
from .source_builders import prepare, promote

pytestmark = pytest.mark.django_db(transaction=True)


def test_census_submit_across_a_recipient_change_is_accepted(response_service):
    """The displayed recipient is pinned even without financial share wording.

    A form open while it changes is out of date, and its Submit is put onto the
    current form and accepted (#3371): the parish's name is no answer.
    """
    harness = response_service
    form = load_form(harness)
    store = harness.service.store
    version = store.active()
    assert (
        form["parish_name"]
        == version.document()["sections"]["parish"][0]["values"]["name"]
    )
    changed = change_configuration(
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
    assert changed.state == "applied"
    with web_login():
        response = post(
            harness.client,
            "/family/submit",
            {
                "baseline": form["baseline"],
                "answers": answers_for(form),
            },
        )
        assert response.status_code == 200, response.content
    assert str(Submission.objects.get().baseline_id) != form["baseline"]


def test_live_additional_question_cannot_be_hidden_or_withdraw_followup(
    live_response_service,
):
    """Production's structural lock prevents unpresented withdrawal of live text."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["additional_information"] = "Preserve this request"
        response = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert response.status_code == 200, response.content
    original = AdditionalInformationItem.objects.get()
    store = harness.service.store
    before = store.active().digest
    result = change_configuration(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"additional_information": False},
            }
        ],
    )
    assert result.state == "failed"
    assert store.active().digest == before
    harness.campaign.refresh_from_db()
    assert harness.campaign.structural_locked
    assert harness.campaign.active_configuration.values["additional_information"]
    with web_login():
        harness.client, response = login(harness.code)
        assert response.status_code == 302
        form = load_form(harness)
        assert form["additional_enabled"]
        # A campaign without an order of its own sends none (#1063).
        assert "page_order" not in form
        assert form["additional_information"] == "Preserve this request"
        response = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers_for(form)},
        )
        assert response.status_code == 200, response.content
    original.refresh_from_db()
    assert original.disposition == "current_actionable"
    assert original.replacement_id is None
    assert AdditionalInformationItem.objects.count() == 1


def test_disabled_additional_field_does_not_replay_prior_text(response_service):
    """A real configuration change suppresses hidden text and permits Submit."""
    harness = response_service
    form = load_form(harness)
    answers = answers_for(form)
    answers["additional_information"] = "Previously requested note"
    result = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert result.status_code == 200, result.content
    store = harness.service.store
    changed = change_configuration(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"additional_information": False},
            }
        ],
    )
    assert changed.state == "applied"
    harness.client, response = login(harness.code)
    assert response.status_code == 302
    form = load_form(harness)
    assert form["additional_enabled"] is False
    assert form["additional_information"] == ""
    assert "Previously requested note" not in str(form)
    result = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers_for(form)},
    )
    assert result.status_code == 200, result.content
    assert (
        Submission.objects.order_by("-family_version")
        .first()
        .answers["additional_information"]
        == ""
    )


def test_testing_shell_reveals_no_household_data(response_service):
    harness = response_service
    response = harness.client.get("/family/")
    assert response.status_code == 200
    assert b"Testing mode" in response.content
    assert b"valid@example.org" not in response.content
    assert not FamilyFormBaseline.objects.exists()
    form = load_form(harness)
    assert form["last_submitted_at"] is None
    assert answers_for(form)["members"]["3"]["email"] == "valid@example.org"
    assert not Submission.objects.exists()


@pytest.mark.parametrize("path", ["/family/form", "/family/submit"])
@pytest.mark.parametrize(
    "loss", ["before", "ended", "eligibility", "rehearsal", "unconfigured"]
)
def test_each_private_form_boundary_rechecks_current_admission(
    response_service, settings, path, loss
):
    """A previously issued baseline cannot authorize data after current access loss.

    ``before`` is a Production campaign's: a Testing draft's form is open
    before its start (#3143).
    """
    from parishkit.stewardship.campaigns.rehearsals import invalidate_rehearsal

    harness = response_service
    if loss == "before":
        harness = activate_response_service(harness)
    form = load_form(harness)
    instant = harness.campaign.active_configuration.starts_at
    if loss == "before":
        instant -= timedelta(seconds=1)
    elif loss == "ended":
        instant = harness.campaign.active_configuration.ends_at
    elif loss == "eligibility":
        corpus = response_source()
        corpus.members[3]["memberStatus"] = "Inactive"
        snapshot, claim = prepare(corpus)
        promote(snapshot, claim, harness.campaign, harness.rings)
    elif loss == "rehearsal":
        invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    else:
        settings.STEWARDSHIP_AUTH_RUNTIME = replace(
            settings.STEWARDSHIP_AUTH_RUNTIME, setup_complete=lambda: False
        )
    body = (
        {}
        if path == "/family/form"
        else {"baseline": form["baseline"], "answers": answers_for(form)}
    )
    with campaign_clock(instant):
        result = post(harness.client, path, body)
    assert result.status_code == (503 if loss == "unconfigured" else 403), (
        result.content
    )
    assert b"valid@example.org" not in result.content
    assert not Submission.objects.exists()


@pytest.mark.parametrize("boundary", ["before", "ended"])
def test_public_dates_explain_availability_without_showing_login_or_household(
    response_service, boundary
):
    """Civil parish dates do not become the previous day in a western browser zone.

    The before-start page is Production's (a Testing draft opens before its
    start, #3143); the ended page is the same in both modes.
    """
    campaign = response_service.campaign.active_configuration
    instant = (
        campaign.starts_at - timedelta(seconds=1)
        if boundary == "before"
        else campaign.ends_at
    )
    with campaign_clock(instant):
        if boundary == "before":
            schedule_production(response_service.campaign)
        response = response_service.client.get("/")
    assert response.status_code == 200
    assert b"family-code" not in response.content
    assert b"valid@example.org" not in response.content
    assert (
        b"opens on" if boundary == "before" else b"Sorry, the campaign is over"
    ) in response.content


def test_minimal_family_acceptance_from_source_to_no_change_change_and_revisit(
    live_response_service,
):
    """Compose the real source, login, submission and overlay for DOM-05."""
    harness = live_response_service
    first = load_form(harness)
    assert (
        post(
            harness.client,
            "/family/submit",
            {"baseline": first["baseline"], "answers": answers_for(first)},
        ).status_code
        == 200
    )
    assert not ProposedChange.objects.exists()
    harness.client, _ = login(harness.code)
    second = load_form(harness)
    answers = answers_for(second)
    answers["members"]["3"]["first_name"] = "Updated Family name"
    assert (
        post(
            harness.client,
            "/family/submit",
            {"baseline": second["baseline"], "answers": answers},
        ).status_code
        == 200
    )
    assert harness.client.get("/family/").status_code == 302
    harness.client, _ = login(harness.code)
    third = load_form(harness)
    assert answers_for(third)["members"]["3"]["first_name"] == "Updated Family name"
    assert next(
        field
        for field in third["members"][0]["fields"]
        if field["name"] == "first_name"
    )["changed"]
    assert Submission.objects.count() == 2 and ProposedChange.objects.count() == 1
    original, updated = Submission.objects.order_by("family_version")
    assert original.answers["members"]["3"]["first_name"] == "Member"
    updated.family.refresh_from_db()
    assert updated.family.first_live_submission_id == original.pk
    assert updated.family.effective_submission_id == updated.pk


@pytest.mark.parametrize("restricted", [False, True])
def test_live_http_no_change_submit_logs_out_and_revisit_shows_status(
    live_response_service, restricted
):
    harness = live_response_service
    with web_login() if restricted else nullcontext():
        form = load_form(harness)
        response = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers_for(form)},
        )
        assert response.status_code == 200, response.content
        # Nothing of the confirmation email it queued (#4165), and no address.
        assert response.json() == {"accepted": True}
        assert harness.client.get("/family/").status_code == 302
        assert not ProposedChange.objects.exists()
        harness.client, response = login(harness.code, harness.client)
        assert response.status_code == 302
        revisited = load_form(harness)
        submitted = Submission.objects.get()
        assert revisited["last_submitted_at"] == submitted.submitted_at.isoformat()
        assert revisited["last_submitted_display"] == parish_instant(
            submitted.submitted_at,
            submitted.family.campaign.active_configuration.timezone,
        )
        assert answers_for(revisited) == answers_for(form)


def test_csrf_and_intermediate_answer_injection_cannot_persist_drafts(response_service):
    harness = response_service
    assert (
        harness.client.post(
            "/family/form",
            {},
            content_type="application/json",
        ).status_code
        == 403
    )
    result = post(
        harness.client,
        "/family/form",
        {"answers": "private draft"},
    )
    assert result.status_code == 422 and b"private draft" not in result.content
    assert not FamilyFormBaseline.objects.exists()
    assert not Submission.objects.exists()


def test_invalid_submit_keeps_session_and_returns_static_errors(response_service):
    harness = response_service
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"]["3"]["email"] = "private-invalid-email"
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert response.status_code == 422
    assert "members.3.email" in response.json()["fields"]
    assert b"private-invalid-email" not in response.content
    assert not Submission.objects.exists()
    assert harness.client.get("/family/").status_code == 200


@pytest.mark.parametrize("edited", [False, True])
def test_source_change_while_open_is_put_onto_the_current_form(
    response_service, edited
):
    """A refresh while the form is open: the Submit is accepted (#3371).

    What the Family changed counts, also over the refreshed value; a value it
    left as its page showed it takes the refreshed one, so it never becomes a
    change that would undo ParishSoft's newer record.
    """
    harness = response_service
    form = load_form(harness)
    answers = answers_for(form)
    if edited:
        answers["members"]["3"]["first_name"] = "Family tab edit"
    data = response_source()
    data.members[3]["firstName"] = "Fresh source"
    data.members[3]["lastName"] = "Fresh surname"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert response.status_code == 200, response.content
    member = Submission.objects.get().answers["members"]["3"]
    assert member["first_name"] == ("Family tab edit" if edited else "Fresh source")
    assert member["last_name"] == "Fresh surname"
    assert [
        (row.field, row.submitted_value) for row in ProposedChange.objects.all()
    ] == ([("first_name", "Family tab edit")] if edited else [])


def test_revisit_never_serializes_hidden_conflicting_source_value(
    live_response_service,
):
    harness = live_response_service
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"]["3"]["first_name"] = "Family chosen name"
    assert (
        post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        ).status_code
        == 200
    )
    data = response_source()
    data.members[3]["firstName"] = "Hidden competing value"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    harness.client, _ = login(harness.code)
    response = post(harness.client, "/family/form", {})
    assert response.status_code == 200
    assert b"Hidden competing value" not in response.content
    field = next(
        field
        for field in response.json()["form"]["members"][0]["fields"]
        if field["name"] == "first_name"
    )
    assert field["value"] == "Family chosen name" and field["conflict"]
    assert set(field) == {
        "name",
        "label",
        "required",
        "max_length",
        "kind",
        "choices",
        "value",
        "available",
        "changed",
        "conflict",
        # Whether the value is a change the parish added (#2008); not here.
        "added",
    }
    assert field["added"] is False


def test_multiple_source_addresses_submit_unchanged_and_revisit(live_response_service):
    """R1-01/02: source and saved comma-joined email prefill remain usable."""
    harness = live_response_service
    data = response_source()
    data.members[3]["emailAddress"] = "second@example.org; first@example.org"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    form = load_form(harness)
    answers = answers_for(form)
    assert answers["members"]["3"]["email"] == "first@example.org, second@example.org"
    response = post(
        harness.client,
        "/family/submit",
        {
            "baseline": form["baseline"],
            "answers": answers,
        },
    )
    assert response.status_code == 200
    assert not ProposedChange.objects.exists()
    harness.client, _ = login(harness.code)
    assert answers_for(load_form(harness)) == answers


@pytest.mark.parametrize("back", [False, True], ids=["signed out", "signed in again"])
def test_a_first_submit_that_arrives_after_the_second_saves_nothing(
    live_response_service, back
):
    """The page says that sending twice does no harm (#4292). So the first try,
    held up on its way until the second was accepted, is refused, also once the
    Family has signed in again: it still carries its own, ended session. (The
    two at once: ``test_simultaneous_duplicate_submit_has_one_atomic_winner``.)
    """
    harness = live_response_service
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"]["3"]["first_name"] = "Second try"
    late = copy(harness.client)
    late.cookies = deepcopy(harness.client.cookies)
    second = post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )
    assert second.status_code == 200, second.content
    if back:
        revisit(harness)
    answers["members"]["3"]["first_name"] = "First try"
    first = post(
        late, "/family/submit", {"baseline": form["baseline"], "answers": answers}
    )
    assert first.status_code == 403
    assert first.json() == {"error": "session_ended"}
    row = Submission.objects.get()
    assert row.answers["members"]["3"]["first_name"] == "Second try"


def test_an_older_tabs_submit_is_accepted(response_service):
    """#3371 (Administrator, 2026-12-19): two tabs are two devices.

    Loading the form again in the same session (a second tab) leaves the first
    tab's form open, so its Submit is accepted, not refused with
    ``reload_required`` as before (#315 M2). The accepted Submit ends the
    session, as every one does, and with it the second tab's form: a Submit
    from that tab then finds the session ended.
    """
    harness = response_service
    first = load_form(harness)
    answers = answers_for(first)
    answers["members"]["3"]["first_name"] = "First tab edit"
    second = load_form(harness)
    assert first["baseline"] != second["baseline"]
    assert FamilyFormBaseline.objects.get(pk=first["baseline"]).state == "open"
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": first["baseline"], "answers": answers},
    )
    assert response.status_code == 200, response.content
    stored = Submission.objects.get()
    assert str(stored.baseline_id) == first["baseline"]
    assert stored.answers["members"]["3"]["first_name"] == "First tab edit"
    assert FamilyFormBaseline.objects.get(pk=second["baseline"]).state == "cancelled"
    response = post(
        harness.client,
        "/family/submit",
        {"baseline": second["baseline"], "answers": answers_for(second)},
    )
    assert response.status_code == 403
    assert Submission.objects.count() == 1
