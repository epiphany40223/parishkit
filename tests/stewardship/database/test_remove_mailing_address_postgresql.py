"""The Family form no longer asks for a mailing address (#3274).

Every stored response still has one, which the server supplies, and a mailing
change given before stays as it was whatever its Family submits later. Through
the real HTTP owner under the restricted web login, so the database's own
guards judge every submit, and with no migration.
"""

import json

import pytest

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import census_additions
from parishkit.stewardship.responses.models import (
    CensusAdditionResolution,
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)

from ..census_factory import address
from .response_builders import (
    answers_for,
    configure,
    form_asking_for_mailing,
    load_form,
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
from .test_refresh_checks_postgresql import census_row, checks
from .test_reviewed_form_postgresql import again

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
        shown = [f for f in form["household"]["fields"] if not f.get("retired")]
        assert [f["name"] for f in shown] == ["home_address", "email_opt_out"]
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
    """A stale form is reviewed and sent again; the mailing change stays."""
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
        assert stale.json()["error"] == "review_required"
        renewed = stale.json()["form"]
        respond(harness, renewed, answers_for(renewed))
    assert snapshot(change) == before
    again(harness)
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


# --- A form open across the upgrade ------------------------------------------


@pytest.fixture
def before_the_change(monkeypatch):
    """The projection of the release before; calling it upgrades. It has no
    schema change of its own."""
    from parishkit.stewardship.responses import baselines, inputs, validation

    for module in (baselines, inputs, validation):
        monkeypatch.setattr(module, "PROJECTION_VERSION", "family-inputs-v12")
    return monkeypatch.undo


@pytest.mark.parametrize("tab", ["page reloaded", "script from before"])
@pytest.mark.parametrize("given", [False, True], ids=["none before", "one before"])
def test_a_form_open_across_the_upgrade_is_reloaded_and_submits(
    response_service, before_the_change, given, tab
):
    """A form with a mailing address typed in it is refused with
    ``reload_required``, storing nothing. Its fresh form takes the Family's
    other edits. The typed mailing address is not an answer any more, also
    from a tab that still runs the script of the release before and sends it
    again; and one given earlier stays as it was."""
    harness, staff, rows = None, None, {}
    if given:
        harness, staff, change, rows = gave(response_service, EARLIER["separate"])
        before = worked(harness, staff, change, "accepted")
    else:
        harness, staff, rows = answered(response_service, lambda answers: None)
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
    typed = {
        "mailing_address": address(line1="7 Typed Road"),
        "mailing_same_as_home": False,
    }
    moved(answers)
    answers["members"]["3"]["first_name"] = "Edited before"
    answers["family"] |= typed
    stored = Submission.objects.count()
    before_the_change()
    with web_login():
        refused = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert refused.status_code == 409
        assert refused.json() == {"error": "reload_required"}
        assert Submission.objects.count() == stored
        renewed = load_form(harness)
        merged = answers_for(renewed)
        moved(merged)
        merged["members"]["3"]["first_name"] = "Edited before"
        if tab == "script from before":
            merged["family"] |= typed
        response = respond(harness, renewed, merged)
    assert (
        FamilyFormBaseline.objects.get(pk=renewed["baseline"]).projection_version
        == "family-inputs-v13"
    )
    assert "7 Typed Road" not in json.dumps(response.answers)
    assert response.answers["family"]["home_address"]["line1"] == "9 Elm Street"
    assert len(changes("first_name")) == len(changes("home_address")) == 1
    assert response.answers["family"]["mailing_address"] == (PO_BOX if given else None)
    assert [snapshot(row) for row in changes("mailing_address")] == (
        [before] if given else []
    )


def test_the_script_from_before_can_draw_the_fresh_form(live_response_service):
    """It needs the mailing field and "same as home" to draw any form, so the
    form still has them, blank, marked retired and labelled for a reader."""
    with web_login():
        household = load_form(live_response_service)["household"]
    (retired,) = [field for field in household["fields"] if field.get("retired")]
    assert retired["name"] == "mailing_address"
    assert retired["label"] == "Mailing address (no longer used)"
    assert set(retired["value"].values()) == {""}
    assert household["mailing_same_as_home"] is False
    asked = household["fields"][0]
    assert set(retired) - {"retired"} == set(asked)
