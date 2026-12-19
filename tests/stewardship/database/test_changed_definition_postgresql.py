"""A Family form left open while a release changes its definition (#3265).

The definition digest covers what the form is built from in the code as well
as the campaign: the versions of the telephone library and of the comparison
rules, field labels, limits. When it changes and the projection version does
not, the open form is out of date: its submission answers ``reload_required``
and stores nothing, and the tab sends the same answers against a fresh form.
Requests run over HTTP as the restricted web login, so the SQL guards are
asked too.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from django.db import connection, transaction

from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.responses import inputs, presentation
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    FamilyFormBaseline,
    ProposedChange,
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.storage import StorageInvariantError

from .auth_builders import signed_in
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    post,
    response_source,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_member_census_postgresql import field
from .test_open_form_postgresql import as_web, open_form, redeem
from .test_response_validation_postgresql import validate

pytestmark = pytest.mark.django_db(transaction=True)

RELOAD = (409, {"error": "reload_required"})


def upgrade_library(patch):
    """The next release has another telephone library and no other change."""
    library = inputs.phonenumbers
    patch.setattr(
        inputs, "phonenumbers", SimpleNamespace(__version__=library.__version__ + ".1")
    )


def relabel_a_field(patch):
    """The next release words a question differently and forgets the version."""
    fields = tuple(
        replace(one, label="Given name") if one.name == "first_name" else one
        for one in inputs.MEMBER_FIELDS
    )
    patch.setattr(inputs, "MEMBER_FIELDS", fields)
    patch.setattr(presentation, "MEMBER_FIELDS", fields)


def compare_by_new_rules(patch):
    """The next release changes a comparison rule and raises only its version."""
    patch.setattr(inputs, "COMPARISON_VERSION", inputs.COMPARISON_VERSION + "-next")


def submit(harness, form, answers):
    """One Submit over HTTP; an uncaught error is the 500 a Family would get."""
    harness.client.raise_request_exception = False
    return post(
        harness.client,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers},
    )


def edited(form, name="Edited"):
    """The form's answers with one changed name and a request to the parish."""
    answers = answers_for(form)
    answers["members"]["3"]["first_name"] = name
    answers["additional_information"] = "Please call us"
    return answers


def assert_out_of_date(harness, form, answers, *, stored=0):
    """Submit, and a retry of it, ask for a fresh form and change nothing."""
    for _ in range(2):
        refused = submit(harness, form, answers)
        assert (refused.status_code, refused.json()) == RELOAD
    assert Submission.objects.count() == stored
    assert SubmissionReceiptOccurrence.objects.count() == stored
    baseline = FamilyFormBaseline.objects.get(pk=form["baseline"])
    assert baseline.state == "open"
    session = FamilySession.objects.get(pk=baseline.family_session_id)
    assert session.revoked_at is None


@pytest.mark.parametrize(
    "release", [upgrade_library, relabel_a_field, compare_by_new_rules]
)
@pytest.mark.parametrize("live", [False, True], ids=["testing", "live"])
def test_a_form_open_across_a_changed_definition_reloads_and_then_submits(
    response_service, monkeypatch, release, live
):
    """Refused with nothing stored; a fresh form takes the same answers."""
    harness = activate_response_service(response_service) if live else response_service
    with web_login():
        old = load_form(harness)
        answers = edited(old)
        release(monkeypatch)
        assert_out_of_date(harness, old, answers)
        assert not ProposedChange.objects.exists()
        assert not AdditionalInformationItem.objects.exists()
        fresh = load_form(harness)
        assert submit(harness, fresh, answers).json()["accepted"] is True
    stored = Submission.objects.get()
    assert stored.mode == ("live" if live else "test")
    assert str(stored.baseline_id) == fresh["baseline"] != old["baseline"]
    assert stored.answers["members"]["3"]["first_name"] == "Edited"
    assert ProposedChange.objects.get().submitted_value == "Edited"
    assert AdditionalInformationItem.objects.get().text == "Please call us"
    # Loading the fresh form leaves the old one open, as another tab's would be
    # (#3371); the accepted Submit ends the session and cancels it.
    assert FamilyFormBaseline.objects.get(pk=old["baseline"]).state == "cancelled"


def test_a_later_response_open_across_the_upgrade_reloads_and_then_submits(
    live_response_service, monkeypatch
):
    """A Family changing its earlier response, drawn as the reviewed form; its
    parish records changed meanwhile too, which alone is no refusal."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        assert submit(harness, form, edited(form)).status_code == 200
        harness.client, _ = login(harness.code)
        old = load_form(harness)
    assert FamilyFormBaseline.objects.get(pk=old["baseline"]).reviewed_view
    data = response_source()
    data.members[3]["nickName"] = "Newer"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    with web_login():
        answers = edited(old, "Again")
        upgrade_library(monkeypatch)
        assert_out_of_date(harness, old, answers, stored=1)
        assert field(old, "nickname")["value"] != "Newer"
        fresh = load_form(harness)
        assert field(fresh, "nickname")["value"] == "Newer"
        assert submit(harness, fresh, edited(fresh, "Again")).status_code == 200
    first, second = Submission.objects.order_by("family_version")
    assert second.prior_submission_id == first.pk
    assert second.validation_source_id == snapshot.pk
    assert second.answers["members"]["3"]["first_name"] == "Again"


def test_staffs_open_form_reloads_and_stays_marked_as_staffs(
    live_response_service, google, monkeypatch
):
    """Open form's session meets the same rule, and keeps who entered it."""
    family = FamilyCampaign.objects.get(
        campaign=live_response_service.campaign, family_duid=1
    )
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    harness = replace(live_response_service, client=admin)
    old = as_web(load_form, harness)
    answers = edited(old)
    upgrade_library(monkeypatch)
    as_web(assert_out_of_date, harness, old, answers)
    fresh = as_web(load_form, harness)
    assert as_web(submit, harness, fresh, answers).status_code == 200
    assert Submission.objects.get().entered_by_id is not None


def test_a_retry_of_an_accepted_response_answers_as_before_the_upgrade(
    live_response_service, monkeypatch
):
    """The reply was lost, so the tab sends it again with its old cookies. The
    session ended with the response, which is what it hears, upgrade or not:
    never a reload, and never a second response."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        answers, cookies = edited(form), harness.client.cookies.copy()
        assert submit(harness, form, answers).status_code == 200

        def again():
            """Send the accepted request once more, exactly as it was."""
            harness.client.cookies = cookies.copy()
            result = submit(harness, form, answers)
            return result.status_code, result.content

        before = again()
        upgrade_library(monkeypatch)
        assert again() == before
    assert before[0] == 403
    assert Submission.objects.count() == 1


def test_a_form_the_new_release_cannot_read_again_is_out_of_date(
    response_service, monkeypatch
):
    """A tighter limit makes the open form's own records unusable. Current
    ones are fine, so the Family must reach the fresh form, not a lasting 503."""
    harness = response_service
    with web_login():
        old = load_form(harness)
    data = response_source()
    data.members[3]["firstName"] = "Al"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    shorter = tuple(
        replace(one, max_length=3) if one.name == "first_name" else one
        for one in inputs.MEMBER_FIELDS
    )
    with web_login():
        monkeypatch.setattr(inputs, "MEMBER_FIELDS", shorter)
        assert_out_of_date(harness, old, answers_for(old))
        load_form(harness)


def overwrite(baseline, **columns):
    """Change a stored digest as only a database owner can, past its guard."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role=replica")
        for name, value in columns.items():
            cursor.execute(
                f'UPDATE stewardship_family_form_baseline SET "{name}"=%s WHERE id=%s',
                [value, baseline],
            )


@pytest.mark.parametrize("column", ["projection_digest", "definition_digest"])
def test_a_baseline_that_contradicts_itself_is_still_an_invariant_error(
    response_service, column
):
    """The projection digest covers the definition's, so a real change moves
    both. One damaged in the row differs alone, and never asks for a reload."""
    with web_login():
        form = load_form(response_service)
    baseline = FamilyFormBaseline.objects.get(pk=form["baseline"])
    overwrite(baseline.pk, **{column: "f" * 64})
    with pytest.raises(StorageInvariantError, match="cannot be verified"):
        validate(response_service, baseline.pk)
    with web_login():
        assert submit(response_service, form, answers_for(form)).status_code == 500
    assert not Submission.objects.exists()


def test_values_read_differently_without_a_new_version_are_an_invariant_error(
    response_service, monkeypatch
):
    """The same definition, with a value the release now reads another way:
    the release's mistake, which ``test_form_projection_is_pinned`` catches."""
    read = inputs.member_field_value

    def no_first_name(member, contact, one):
        """The next release calls the first name unavailable."""
        hidden = one.name == "first_name"
        return KnownValue(False) if hidden else read(member, contact, one)

    with web_login():
        form = load_form(response_service)
    monkeypatch.setattr(inputs, "member_field_value", no_first_name)
    baseline = FamilyFormBaseline.objects.get(pk=form["baseline"])
    with pytest.raises(StorageInvariantError, match="cannot be verified"):
        validate(response_service, baseline.pk)
