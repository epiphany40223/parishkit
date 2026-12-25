"""The Family form no longer asks for a mailing address (#3274).

Every stored response still has one, which the server supplies, and a mailing
change given before stays as it was whatever its Family submits later. Through
the real HTTP owner under the restricted web login, so the database's own
guards judge every submit, and with no migration.
"""

import json

import pytest

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import census_additions, presentation
from parishkit.stewardship.responses.models import (
    CensusAdditionResolution,
    ProposedChange,
    Submission,
)

from ..census_factory import address
from .auth_builders import signed_in
from .response_builders import (
    answers_for,
    configure,
    form_asking_for_mailing,
    post,
    respond,
)
from .role_grants import web_login
from .test_census_add_page_postgresql import worklist
from .test_census_additions_postgresql import add, address_form, campaign_of
from .test_census_pipeline_review_postgresql import decide, mark
from .test_census_refresh_sources_postgresql import answered
from .test_census_review_postgresql import fresh
from .test_home_address_prefill_postgresql import DRAWN, refresh
from .test_ministry_responses_postgresql import revisit
from .test_open_form_postgresql import as_web, open_form, redeem
from .test_published_refresh_postgresql import new_member
from .test_refresh_checks_postgresql import census_row, checks
from .test_reviewed_form_postgresql import again
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

PO_BOX = address(line1="PO Box 9", city="Mailville")
EDITED = address(line1="PO Box 10", city="Mailville")
# A mailing answer given before: "same as home", or one of its own.
EARLIER = {
    "separate": {"mailing_address": PO_BOX, "mailing_same_as_home": False},
    "same as home": {"mailing_address": DRAWN, "mailing_same_as_home": True},
}
# What Staff did with its change, and the value then in force.
STEPS = {
    "open": ("To review", None),
    "accepted": ("To enter by hand", None),
    "edited": ("To enter by hand", EDITED),
    "ignored": ("Ignored", None),
    "entered": ("Entered by hand", None),
    "edited and entered": ("Entered by hand", EDITED),
}


def gave(harness, earlier, *, live=True, more=lambda answers: None):
    """A Family gave the mailing answer ``earlier`` while the form asked for
    one: its harness, a Staff member, its mailing change and all its changes."""

    def edit(answers):
        """The mailing answer, and anything ``more``."""
        answers["family"] |= earlier
        more(answers)

    with form_asking_for_mailing():
        harness, staff, rows = answered(harness, edit, live=live)
    return harness, staff, rows["mailing_address"], rows


def worked(harness, staff, change, step):
    """Take ``change`` to ``step`` as Staff do; the change as it then is."""
    if step.startswith("edited"):
        decide(harness, staff, [change], "edit", value=EDITED)
    elif step != "open":
        decide(harness, staff, [change], "ignore" if step == "ignored" else "accept")
    if step.endswith("entered"):
        mark(harness, staff, [change])
    return snapshot(change)


def snapshot(change):
    """Everything stored about a change."""
    return ProposedChange.objects.values().get(pk=change.pk)


def moved(answers):
    """The Family changes its home street."""
    answers["family"]["home_address"] = DRAWN | {"line1": "9 Elm Street"}


def changes(field):
    """Every change of a household field, oldest first."""
    return list(ProposedChange.objects.filter(field=field).order_by("created_at"))


# --- Nothing given before ----------------------------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "Testing"])
def test_a_family_that_never_gave_one_stores_a_blank_one(response_service, live):
    """The form asks for a home address and the opt-out. The response says no
    mailing address, makes no change of one, and never repeats home's."""
    harness, _, rows = answered(response_service, moved, live=live)
    assert set(rows) == {"home_address"}
    for change in (None, moved, None):
        form, response = again(harness, change)
        fields = form["household"]["fields"]
        assert [f["name"] for f in fields] == ["home_address", "email_opt_out"]
        assert "mailing" not in json.dumps(form["household"]).lower()
        family = response.answers["family"]
        assert (family["mailing_address"], family["mailing_same_as_home"]) == (
            None,
            False,
        )
    assert response.mode == ("live" if live else "test")
    assert changes("mailing_address") == []
    assert len(changes("home_address")) == 1


# --- Given before ------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(EARLIER))
@pytest.mark.parametrize("step", sorted(STEPS))
def test_an_earlier_mailing_change_stays_as_staff_left_it(response_service, step, kind):
    """The Family submits again, unchanged and with a new home address, with a
    refresh between: the one mailing change is stored exactly as it was, so it
    is never withdrawn, replaced, reopened or a Conflict. The form gives no
    sign of it, and "same as home" ends once the addresses differ."""
    harness, staff, change, _ = gave(response_service, EARLIER[kind])
    before = worked(harness, staff, change, step)
    stage, edited = STEPS[step]
    in_force = edited or EARLIER[kind]["mailing_address"]
    same = kind == "same as home" and edited is None
    for edit, still_same in ((None, same), (None, same), (moved, False), (None, False)):
        form, response = again(harness, edit)
        told = json.dumps(form["household"])
        assert "Mailville" not in told
        assert not any(field["conflict"] for field in form["household"]["fields"])
        family = response.answers["family"]
        assert family["mailing_address"] == in_force
        assert family["mailing_same_as_home"] is still_same
        assert snapshot(change) == before
        refresh(harness, worker=True, sendNoMail=False)
        assert snapshot(change) == before
    assert changes("mailing_address") == [fresh(change)]
    assert checks(proposal=change) == []
    (home,) = changes("home_address")
    assert (home.decision, home.execution) == ("unreviewed", "pending")
    row = census_row(harness, change)
    assert (row["label"], str(Stage(row["stage"]).label)) == ("Mailing address", stage)
    assert row["family_answer"].startswith(
        EARLIER[kind]["mailing_address"]["line1"]
    ) and row["edited"].startswith(edited["line1"] if edited else "")


@pytest.mark.parametrize("kind", sorted(EARLIER))
def test_a_testing_mailing_change_is_kept_too(response_service, kind):
    """The same in a Testing rehearsal, whose answers Staff also work."""
    harness, staff, change, _ = gave(response_service, EARLIER[kind], live=False)
    before = worked(harness, staff, change, "edited")
    for edit in (None, moved, None):
        _, response = again(harness, edit)
        assert response.mode == "test"
        assert response.answers["family"]["mailing_address"] == EDITED
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


def test_a_separate_mailing_address_made_the_home_one_is_not_same_as_home(
    response_service,
):
    """A Family with a separate mailing address makes it its home address. The
    addresses then match, but nobody ticked "same as home": the response keeps
    the earlier flag (False), so the flag is not invented (the earlier answer's
    flag is what decides it, not the address comparison alone)."""
    harness, _, change, _ = gave(response_service, EARLIER["separate"])
    _, response = again(
        harness, lambda a: a["family"].update(home_address=dict(PO_BOX))
    )
    family = response.answers["family"]
    assert family["home_address"] == PO_BOX
    assert family["mailing_address"] == PO_BOX
    assert family["mailing_same_as_home"] is False
    assert changes("mailing_address") == [fresh(change)]


def test_staff_still_work_it_after_the_family_submits_again(response_service):
    """Accepted, edited, entered and sent back to review on a later response
    of the Family's, and kept at each of them."""
    harness, staff, change, _ = gave(response_service, EARLIER["separate"])
    again(harness, moved)
    for step in (
        lambda: decide(harness, staff, [fresh(change)], "accept"),
        lambda: decide(harness, staff, [fresh(change)], "back_to_review"),
        lambda: decide(harness, staff, [fresh(change)], "edit", value=EDITED),
        lambda: mark(harness, staff, [fresh(change)]),
        # The mark is undone, then the decision.
        lambda: decide(
            harness, staff, [fresh(change)], "back_to_review", note="Typed wrong"
        ),
        lambda: decide(harness, staff, [fresh(change)], "back_to_review"),
        lambda: decide(harness, staff, [fresh(change)], "ignore"),
    ):
        version = fresh(change).version
        step()
        before = snapshot(change)
        assert before["version"] > version
        again(harness)
        assert snapshot(change) == before
    assert len(changes("mailing_address")) == 1


@pytest.mark.parametrize("step", ["edited", "ignored", "entered"])
def test_a_decision_while_the_form_is_open_is_kept(response_service, step):
    """The answer is what the open form stands for, so a decision made since
    neither refuses the submit nor is lost; nor on the next response."""
    harness, staff, change, _ = gave(response_service, EARLIER["separate"])
    with web_login():
        form = revisit(harness)
    before = worked(harness, staff, change, step)
    with web_login():
        response = respond(harness, form, answers_for(form))
    assert response.answers["family"]["mailing_address"] == PO_BOX
    assert snapshot(change) == before
    again(harness, moved)
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


def test_a_refresh_while_the_form_is_open_keeps_it(response_service):
    """A stale form's Submit is put onto the current form (#3371); the mailing
    change stays."""
    harness, staff, change, _ = gave(response_service, EARLIER["separate"])
    with web_login():
        form = revisit(harness)
    before = worked(harness, staff, change, "edited")
    refresh(harness, worker=True, sendNoMail=True)
    with web_login():
        stale = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers_for(form)},
        )
        assert stale.status_code == 200, stale.content
    assert snapshot(change) == before
    again(harness)
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


@pytest.mark.parametrize("kind", sorted(EARLIER))
def test_the_last_of_two_devices_submits_keeps_it(response_service, kind):
    """Both devices had the form open. The later Submit is put onto the
    earlier one's response, and the mailing change is as Staff left it."""
    harness, staff, change, _ = gave(response_service, EARLIER[kind])
    before = worked(harness, staff, change, "accepted")
    phone, laptop = Device.open(harness), Device.open(harness)
    phone.answers["members"]["3"]["first_name"] = "From the phone"
    laptop.answers["additional_information"] = "From the laptop"
    for device in (phone, laptop):
        response, _ = device.submit()
        family = response.answers["family"]
        assert family["mailing_address"] == EARLIER[kind]["mailing_address"]
        assert family["mailing_same_as_home"] is (kind == "same as home")
    assert response.answers["members"]["3"]["first_name"] == "From the phone"
    assert response.answers["additional_information"] == "From the laptop"
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


@pytest.mark.usefixtures("google")
@pytest.mark.parametrize("kind", sorted(EARLIER))
def test_staffs_open_form_keeps_it(response_service, kind):
    """Staff fill in the form for a Family that gave one: they get the
    Family's other answers, no mailing address, and their Submit keeps it."""

    def renamed(answers):
        """Another answer of the Family's, which Staff's form must show."""
        answers["members"]["3"]["first_name"] = "Requested"

    harness, staff, change, _ = gave(response_service, EARLIER[kind], more=renamed)
    before = worked(harness, staff, change, "accepted")
    stored = Submission.objects.order_by("-family_version").first()
    admin, signed = signed_in()
    assert signed.status_code == 302
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    form = as_web(post, admin, "/family/form", {}).json()["form"]
    answers = answers_for(form)
    assert set(answers["family"]) == {"home_address", "email_opt_out"}
    assert answers["family"]["home_address"] == DRAWN
    assert answers["members"]["3"]["first_name"] == "Requested"
    sent = {"baseline": form["baseline"], "answers": answers}
    result = as_web(post, admin, "/family/submit", sent)
    assert result.status_code == 200, result.content
    response = Submission.objects.order_by("-family_version").first()
    assert response.entered_by_id is not None and stored.entered_by_id is None
    assert response.answers["family"] == stored.answers["family"]
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


def test_a_response_without_census_between_keeps_it(response_service):
    """While the campaign asks only about Ministries, and after it asks for
    census again, the change and its "same as home" are as they were."""
    harness, staff, change, _ = gave(
        response_service, EARLIER["same as home"], live=False
    )
    before = worked(harness, staff, change, "accepted")
    configure(harness, census=False)
    form, response = again_without_census(harness)
    assert form["household"] is None and response.answers["family"] == {}
    assert snapshot(change) == before
    configure(harness)
    _, response = again(harness)
    family = response.answers["family"]
    assert family["mailing_address"] == DRAWN and family["mailing_same_as_home"]
    assert snapshot(change) == before and len(changes("mailing_address")) == 1


def again_without_census(harness):
    """The Family's response while the campaign asks no census questions."""
    with web_login():
        form = revisit(harness)
        answers = answers_for(form) | {
            "members": {member["id"]: {} for member in form["members"]}
        }
        return form, respond(harness, form, answers)


@pytest.mark.usefixtures("earlier_rule")
def test_the_rule_before_the_reviewed_form_carries_it_too(response_service):
    """A response judged by that rule replaces the change with the same one,
    its decision carried, as it does every unchanged answer."""
    harness, staff, change, _ = gave(response_service, EARLIER["separate"])
    worked(harness, staff, change, "ignored")
    again(harness, moved)
    old, new = changes("mailing_address")
    assert (old.execution, old.superseded_by_id) == ("superseded", new.pk)
    assert (new.submitted_value, new.decision, new.execution) == (
        PO_BOX,
        "ignored",
        "pending",
    )


# --- Added by the parish before ----------------------------------------------


@pytest.mark.parametrize("over_ignored", [False, True], ids=["alone", "over ignored"])
def test_an_added_mailing_change_is_not_the_familys_answer(
    response_service, monkeypatch, over_ignored
):
    """Staff added one while Add still offered it. The Family neither sees nor
    answers it: its submits leave the addition, and an ignored change of the
    Family's under it, as they are, and withdrawing it never makes an open
    form stale."""
    harness, staff, rows = answered(response_service, moved)
    if over_ignored:
        with form_asking_for_mailing():
            again(harness, lambda found: found["family"].update(EARLIER["separate"]))
        (change,) = changes("mailing_address")
        worked(harness, staff, change, "ignored")
    campaign = campaign_of(rows)
    with monkeypatch.context() as earlier:
        fields = ("home_address", "mailing_address")
        earlier.setattr(census_additions, "FAMILY_ADD_FIELDS", fields)
        earlier.setattr(
            census_additions, "ADD_FIELDS", census_additions.MEMBER_ADD_FIELDS + fields
        )
        posted = address_form(rows, "mailing_address", line1="5 New St")
        addition, _ = add(harness, staff, campaign, posted)
    before = [snapshot(row) for row in changes("mailing_address")]
    expected = PO_BOX if over_ignored else None
    for edit in (None, moved):
        form, response = again(harness, edit)
        assert "5 New St" not in json.dumps(form["household"])
        assert response.answers["family"]["mailing_address"] == expected
    with web_login():
        form = revisit(harness)
    worklist(harness, staff, campaign, "withdraw", {f"add-{addition.pk}": 1})
    with web_login():
        respond(harness, form, answers_for(form))
    assert [snapshot(row) for row in changes("mailing_address")] == before
    (step,) = CensusAdditionResolution.objects.filter(addition=addition)
    assert step.action == "withdrawn"


# --- A form open across the upgrade that took the field off its data ---------


def opened_before(harness, monkeypatch):
    """A form opened under the release before #3285, whose data had the retired
    field too. Nothing else of an open form was different."""
    drawn = presentation._household_presentation

    def with_the_field(*args):
        """Today's household, and the retired field after it."""
        household = drawn(*args)
        retired = {"name": "mailing_address", "value": address(line1=""), "retired": 1}
        return household | {
            "fields": [*household["fields"], retired],
            "mailing_same_as_home": False,
        }

    with monkeypatch.context() as before, web_login():
        before.setattr(presentation, "_household_presentation", with_the_field)
        return revisit(harness)


@pytest.mark.parametrize("meanwhile", [False, True], ids=["as drawn", "refreshed"])
@pytest.mark.parametrize("given", [False, True], ids=["none before", "one before"])
def test_a_form_open_across_the_upgrade_is_accepted(
    response_service, monkeypatch, given, meanwhile
):
    """Nothing is lost: the Family's edits and New Member are taken, and a
    mailing address given earlier stays as it was. A value that ParishSoft
    changed meanwhile is still noticed, and kept."""
    if given:
        harness, staff, change, _ = gave(response_service, EARLIER["separate"])
        before = worked(harness, staff, change, "accepted")
    else:
        harness, _, _ = answered(response_service, lambda answers: None)
    form = opened_before(harness, monkeypatch)
    # The script of that release leaves the field out of what it sends.
    fields = form["household"]["fields"]
    assert fields.pop()["retired"]
    answers = answers_for(form)
    moved(answers)
    answers["members"]["3"]["first_name"] = "Edited before"
    new_member(answers)
    if meanwhile:
        refresh(harness, sendNoMail=True)
    with web_login():
        response = respond(harness, form, answers)
    # An out-of-date form's Submit is stored with the fresh form it was put onto.
    assert (str(response.baseline_id) != form["baseline"]) is meanwhile
    assert response.answers["family"] == {
        "home_address": DRAWN | {"line1": "9 Elm Street"},
        "email_opt_out": meanwhile,
        "mailing_address": PO_BOX if given else None,
        "mailing_same_as_home": False,
    }
    assert response.answers["members"]["3"]["first_name"] == "Edited before"
    (added,) = response.answers["proposed_members"].values()
    assert added["first_name"] == "Newly"
    for field in ("first_name", "home_address", "new_member"):
        assert len(changes(field)) == 1
    assert [snapshot(row) for row in changes("mailing_address")] == (
        [before] if given else []
    )


@pytest.mark.parametrize("name", sorted(EARLIER["separate"]))
def test_a_submit_that_sends_one_is_refused(response_service, name):
    """No page sends one, so it is refused as any unknown answer (#3285): it
    stores nothing, changes no earlier one, and the form stays open."""
    harness, staff, change, _ = gave(response_service, EARLIER["separate"])
    before = worked(harness, staff, change, "accepted")
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        forged = {"mailing_address": EDITED, "mailing_same_as_home": True}
        extra = answers["family"] | {name: forged[name]}
        stored = Submission.objects.count()
        refused = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers | {"family": extra}},
        )
        assert refused.status_code == 422
        assert refused.json() == {
            "error": "validation",
            "fields": {"family": "Review every household census field."},
        }
        assert Submission.objects.count() == stored
        response = respond(harness, form, answers)
    assert response.answers["family"]["mailing_address"] == PO_BOX
    assert snapshot(change) == before and len(changes("mailing_address")) == 1
