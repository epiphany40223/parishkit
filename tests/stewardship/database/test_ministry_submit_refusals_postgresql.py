"""A submit is never refused over a Ministry request (#3307; 0246).

And it withdraws only what the Family took back (review pipeline spec, "Which
requests a submit may withdraw"). These tests run the real form and Staff's
services in the orders that used to fail:

- a New Member's request, after the Family had submitted without a change: each
  case runs with and without such a submit, which makes no difference;
- a decision on a request, or on a New Member, undone while the form is open;
- a request the parish added, reopened while the form is open;
- a New Member the tab kept after a refresh, whom the fresh form no longer has.
"""

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.responses import ministry_requests, reviewed, submission
from parishkit.stewardship.responses.ministry_requests import proposed_in_scope
from parishkit.stewardship.responses.models import ProposedChange
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import member
from .census_decisions import decide, mark
from .earlier_guards import definition_before
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    ministry_source,
    post,
    respond,
    revisit,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_ministry_followup_postgresql import legacy_assign
from .test_ministry_reports_postgresql import actor
from .test_ministry_review_postgresql import decide as decide_ministry
from .test_ministry_review_postgresql import drawn_at
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0246_ministry_submit_refusals.sql"
).read_text(encoding="utf-8")
SCOPE = "stewardship_ministry_proposed_scope_v1"
COMPLETE = "stewardship_ministry_submission_effects_v1"
# How many unchanged submits come before the step under test.
GAPS = pytest.mark.parametrize("gap", [0, 2])
WHO = pytest.mark.parametrize("who", ["member", "new member"])
DECISIONS = pytest.mark.parametrize("action", ["accept", "edit", "ignore"])


# --- The Family and Staff ----------------------------------------------------

# Every step is a real one: the form over HTTP on the restricted web login, and
# Staff's decisions through the services of Census changes and Ministry requests.
# The campaign offers Choir (4), which Member 3 is in, and Food pantry (9) and
# Ushers (11), which nobody is in.
MEMBER = "3"
OPEN = ("new", "assigned", "in_progress")


def group(who):
    """The answers' group of a Member's DUID or a New Member's key."""
    return "members" if who == MEMBER else "proposed_members"


def source(first_name="Pat"):
    """ParishSoft's data, with Member 3's first name as given."""
    data = ministry_source()
    data.ministry_types[11] = {"id": 11, "name": "Ushers"}
    data.ministry_type_memberships[11] = {"membership": []}
    data.members[3]["firstName"] = first_name
    return data


def joins(who, *ministries):
    """A change that sets which Ministries ``who`` asks to join."""

    def apply(answers):
        """Leave a Member's request to leave a Ministry as drawn."""
        answers["ministries"][group(who)][who]["join"] = sorted(ministries)

    return apply


def leaves(answers):
    """A change: Member 3 asks to leave Choir."""
    answers["ministries"]["members"][MEMBER]["leave"] = [4]


def renamed(key):
    """A change that gives a New Member another first name."""

    def apply(answers):
        """Leave the person's Ministries as drawn."""
        answers["proposed_members"][key]["first_name"] = "Renamed"

    return apply


def added(key, *ministries):
    """A change that adds a New Member who asks to join ``ministries``."""

    def apply(answers):
        """Give the person and the choices together, as the form does."""
        answers["proposed_members"][key] = member(first_name="New", last_name="Person")
        answers["ministries"]["proposed_members"][key] = {"join": sorted(ministries)}

    return apply


def removed(key):
    """A change that removes a New Member the form shows."""

    def apply(answers):
        """Take the person and the choices out together."""
        del answers["proposed_members"][key]
        del answers["ministries"]["proposed_members"][key]

    return apply


class Home:
    """One Family in a live campaign, or in its Testing rehearsal."""

    def __init__(self, harness, *, live=True):
        snapshot, claim = prepare(source())
        harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)
        configure(harness, selected=(4, 9, 11))
        self.harness = activate_response_service(harness) if live else harness
        self.staff = actor(self.harness, {"staff"}, ())
        self.admin = user("admin@example.org").pk

    # --- The Family ---

    def open(self):
        """The Family signs in; its form, for ``send``."""
        with web_login():
            return revisit(self.harness)

    def send(self, form, *changes):
        """Submit ``form`` as drawn, then ``changes``d; the new response."""
        with web_login():
            answers = answers_for(form)
            for change in changes:
                change(answers)
            return respond(self.harness, form, answers)

    def submit(self, *changes):
        """Sign in and submit in one step."""
        return self.send(self.open(), *changes)

    def add(self, *ministries, unchanged=0):
        """Add a New Member, then submit ``unchanged`` more times; their key."""
        key = str(uuid4())
        self.submit(added(key, *ministries))
        for _ in range(unchanged):
            self.submit()
        return key

    # --- ParishSoft and Staff ---

    def refresh(self, first_name):
        """A refresh that brings Member 3's ``first_name``: a form drawn before it
        with another one is answered with a fresh form to review."""
        snapshot, claim = prepare(source(first_name))
        self.harness.snapshot = promote(
            snapshot, claim, self.harness.campaign, self.harness.rings
        )

    def person(self, key):
        """The New Member's newest change."""
        return (
            ProposedChange.objects.filter(entity_key=key, field="new_member")
            .order_by("-submission__family_version")
            .first()
        )

    def decide_person(self, key, action, **options):
        """One decision of Census changes on the New Member; ``enter`` marks them
        Entered by hand, accepting them first if needed."""
        if action == "enter":
            mark(self.harness, self.admin, [self.person(key)])
            return
        decide(self.harness, self.admin, [self.person(key)], action, **options)

    def request(self, who, ministry):
        """The newest request of ``who`` about ``ministry``."""
        return (
            MinistryRequest.objects.filter(entity_key=who, ministry_duid=ministry)
            .order_by("-submission__family_version")
            .first()
        )

    def decide_request(self, request, action, *, note="", **fields):
        """One decision of Ministry requests on ``request``."""
        request.refresh_from_db()
        decide_ministry(
            self.harness,
            self.staff,
            action,
            request,
            note=note,
            fields={name: [value] for name, value in fields.items()},
        )

    def add_request(self, ministry, action="join"):
        """Staff add a request for Member 3, which starts accepted."""
        decide_ministry(
            self.harness,
            self.staff,
            "add",
            fields={
                "value_member": [MEMBER],
                "value_ministry": [str(ministry)],
                "value_action": [action],
            },
        )
        return MinistryRequest.objects.filter(parish_added=True).latest("created_at")

    def assign(self, request):
        """Assign ``request``, as Staff could before #552."""
        request.refresh_from_db()
        legacy_assign(self.harness, self.admin, request, self.admin)
        request.refresh_from_db()

    # --- What is stored and drawn ---

    def states(self, who):
        """Each request of ``who``, oldest first, as (Ministry, state)."""
        return list(
            MinistryRequest.objects.filter(entity_key=who)
            .order_by("ministry_duid", "submission__family_version")
            .values_list("ministry_duid", "state")
        )

    def words(self, who, stage="history"):
        """The line Ministry requests shows under the stage of each request of
        ``who`` that it lists there."""
        rows = drawn_at(self.harness, self.staff, stage)
        keys = MinistryRequest.objects.filter(entity_key=who).order_by("ministry_duid")
        return [
            str(rows[str(key)]["decision_label"])
            for key in keys.values_list("pk", flat=True)
            if str(key) in rows
        ]


class Tab:
    """A browser tab: its form, what that drew, and the Family's answers so far.

    ``submit`` does what family-v1.js does with the answer. When the form must be
    reviewed, the tab takes the fresh form, puts the Family's own edits back on
    it, and asks about a New Member that changed elsewhere (``keep`` is "Keep my
    household request"). Only the Ministry choices the tab itself changed are put
    back, so a New Member the fresh form lacks comes with none ticked.
    """

    def __init__(self, home):
        self.home = home
        self.form = home.open()
        self.client = home.harness.client
        self.base, self.now = answers_for(self.form), answers_for(self.form)

    def change(self, *changes):
        """Edit the answers."""
        for change in changes:
            change(self.now)

    def submit(self, *, keep=True):
        """Whether the answers were accepted; else the fresh form is open."""
        with web_login():
            response = post(
                self.client,
                "/family/submit",
                {"baseline": self.form["baseline"], "answers": self.now},
            )
        body = response.json()
        if response.status_code == 409 and body["error"] == "review_required":
            self.rebase(body["form"], keep)
            return False
        assert (response.status_code, body.get("accepted")) == (200, True), body
        return True

    def took_out(self, key):
        """Whether the Family removed a New Member this form shows."""
        shown = key in self.base["proposed_members"]
        return shown and key not in self.now["proposed_members"]

    def rebase(self, form, keep):
        """Put this tab's edits on a fresh form (``accept`` in family-v1.js)."""
        before, mine, fresh = self.base, self.now, answers_for(form)
        result = answers_for(form)
        people = result["proposed_members"]
        for key in {*mine["proposed_members"], *before["proposed_members"]}:
            edited = mine["proposed_members"].get(key)
            old = before["proposed_members"].get(key)
            if edited == old:
                continue
            refreshed = fresh["proposed_members"].get(key)
            if old != refreshed and edited != refreshed and not keep:
                edited = refreshed
            people[key] = edited
            if edited is None:
                del people[key]
        choices = result["ministries"]
        choices["proposed_members"] = {
            key: choices["proposed_members"].get(key, {"join": []}) for key in people
        }
        offered = {option["id"] for option in form["ministries"]["options"]}
        for name, members in choices.items():
            for who, entry in members.items():
                current = form["ministries"][name].get(who, {}).get("current", [])
                for action, ministries in entry.items():
                    old, edited = (
                        set(side["ministries"][name].get(who, {}).get(action, []))
                        for side in (before, mine)
                    )
                    allowed = {
                        ministry
                        for ministry in offered & (old ^ edited)
                        if (ministry in current) == (action == "leave")
                    }
                    entry[action] = sorted(set(ministries) - allowed | allowed & edited)
        self.form, self.base, self.now = form, fresh, result


def drawn(form, who):
    """The Ministries the form shows ``who`` asking to join, or None when the form
    does not have the person."""
    entry = form["ministries"][group(who)].get(who)
    return None if entry is None else entry["join"]


# --- A New Member after an unchanged submit -----------------------------------


@pytest.mark.parametrize(
    "gap,live",
    [(0, True), (1, True), (3, True), (1, False)],
    ids=["live-0", "live-1", "live-3", "testing-1"],
)
def test_ignoring_a_new_member_never_blocks_the_family(response_service, gap, live):
    """The issue's case, with two Ministries. The open requests are withdrawn at
    the next submit, and a second Ignore after an undo works the same way."""
    home = Home(response_service, live=live)
    key = home.add(9, 11, unchanged=gap)
    assert home.states(key) == [(9, "new"), (11, "new")]
    home.decide_person(key, "ignore")
    home.submit()
    assert home.states(key) == [(9, "cancelled"), (11, "cancelled")]
    home.submit()

    home.decide_person(key, "back_to_review")
    form = home.open()
    assert drawn(form, key) == []
    home.send(form, joins(key, 9))
    for _ in range(gap):
        home.submit()
    home.decide_person(key, "ignore")
    home.submit()
    home.submit()
    assert home.states(key) == [
        (9, "cancelled"),
        (9, "cancelled"),
        (11, "cancelled"),
    ]
    assert home.person(key).decision == "ignored"


@GAPS
def test_the_family_withdraws_a_new_members_request(response_service, gap):
    """Unticking one Ministry, then the other, withdraws each."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=gap)
    home.submit(joins(key, 11))
    assert home.states(key) == [(9, "cancelled"), (11, "new")]
    for _ in range(gap):
        home.submit()
    home.submit(joins(key))
    assert home.states(key) == [(9, "cancelled"), (11, "cancelled")]
    assert drawn(home.open(), key) == []


@GAPS
def test_decided_work_can_still_be_withdrawn_or_asked_again(response_service, gap):
    """An accepted New Member's accepted request is withdrawn, and one Staff
    ignored is asked for again."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=gap)
    home.decide_person(key, "accept")
    home.decide_request(home.request(key, 9), "accept")
    home.decide_request(home.request(key, 11), "ignore")
    form = home.open()
    assert drawn(form, key) == [9]
    home.send(form, joins(key, 11))
    assert home.states(key) == [(9, "cancelled"), (11, "superseded"), (11, "new")]
    assert home.person(key).decision == "approved"


@GAPS
def test_removing_a_new_member_withdraws_their_requests(response_service, gap):
    """Before this, one unchanged submit was enough to leave them with Staff."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=gap)
    home.submit(removed(key))
    assert home.states(key) == [(9, "cancelled"), (11, "cancelled")]
    home.submit()


@GAPS
def test_a_new_member_hidden_for_a_while_comes_back(response_service, gap):
    """Staff accept a request, ignore the person and undo that: the request is
    still accepted, and the Family can still withdraw it."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    home.decide_request(home.request(key, 9), "accept")
    home.decide_person(key, "ignore")
    form = home.open()
    assert drawn(form, key) is None
    home.send(form)
    home.decide_person(key, "back_to_review")
    form = home.open()
    assert drawn(form, key) == [9]
    home.send(form, joins(key))
    assert home.states(key) == [(9, "cancelled")]


@GAPS
@pytest.mark.parametrize("action", ["ignore", "enter"])
def test_a_new_member_decided_while_the_form_is_open(response_service, gap, action):
    """The form still has the person, so the Family can withdraw one request and
    leave the other, whatever Staff did meanwhile."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=gap)
    form = home.open()
    home.decide_person(key, action)
    home.send(form, joins(key, 11))
    assert home.states(key) == [(9, "cancelled"), (11, "new")]
    home.submit()
    # An ignored person's open request is withdrawn; an entered one's stays.
    kept = "new" if action == "enter" else "cancelled"
    assert home.states(key) == [(9, "cancelled"), (11, kept)]


@GAPS
def test_an_entered_new_members_request_stays_with_staff(response_service, gap):
    """A later form does not have the person, so it says nothing of them; nor
    does removing them on a form that was open already (#3310)."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    form = home.open()
    home.decide_person(key, "enter")
    home.send(form, removed(key))
    assert home.states(key) == [(9, "new")]
    home.submit()
    home.submit()
    assert home.states(key) == [(9, "new")]


@GAPS
@pytest.mark.parametrize("accepted", [False, True])
def test_an_ignore_of_the_person_undone_while_the_form_is_open(
    response_service, gap, accepted
):
    """The form does not have the person, but nobody took their requests back:
    both stay, and the next form shows them ticked."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=gap)
    home.decide_person(key, "ignore")
    form = home.open()
    assert drawn(form, key) is None
    home.decide_person(key, "back_to_review")
    if accepted:
        home.decide_person(key, "accept")
    home.send(form)
    assert home.states(key) == [(9, "new"), (11, "new")]
    assert home.person(key).execution == "pending"
    assert drawn(home.open(), key) == [9, 11]


@GAPS
def test_an_ignore_made_again_while_the_form_is_open(response_service, gap):
    """What counts is whether the person is ignored at the submit."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    home.decide_person(key, "ignore")
    form = home.open()
    home.decide_person(key, "back_to_review")
    home.decide_person(key, "ignore")
    home.send(form)
    assert home.states(key) == [(9, "cancelled")]


@GAPS
def test_an_entry_of_the_person_undone_while_the_form_is_open(response_service, gap):
    """The form did not have the person, so their requests stay with Staff."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    home.decide_person(key, "enter")
    form = home.open()
    home.decide_person(key, "back_to_review", note="Not typed yet")
    home.send(form)
    assert home.states(key) == [(9, "new")]


def test_a_decision_undone_after_the_person_was_ignored(response_service):
    """The person is still ignored, so a request Staff reopen is withdrawn at the
    Family's next submit, though earlier ones left it as it was decided."""
    home = Home(response_service)
    key = home.add(9, unchanged=1)
    request = home.request(key, 9)
    home.decide_request(request, "accept")
    home.decide_person(key, "ignore")
    home.submit()
    home.submit()
    assert home.states(key) == [(9, "resolved")]
    home.decide_request(request, "back_to_review")
    home.submit()
    assert home.states(key) == [(9, "cancelled")]


# --- A New Member the tab kept ------------------------------------------------


def kept_tab(home, key, *changes):
    """The Family edits the person, Staff enter them and a refresh comes: the tab
    is answered with a form that lacks the person, and keeps them."""
    tab = Tab(home)
    tab.change(*changes)
    home.decide_person(key, "enter")
    home.refresh("Changed")
    assert tab.submit() is False
    assert drawn(tab.form, key) is None and key in tab.now["proposed_members"]
    return tab


@GAPS
@pytest.mark.parametrize("ticked", [(), (9, 11)])
def test_a_new_member_kept_after_staff_entered_them(response_service, gap, ticked):
    """The page sends the person with no Ministry ticked. Nobody unticked one, so
    each request stays with Staff, also when the Family ticks it again."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    tab = kept_tab(home, key, renamed(key))
    assert tab.now["ministries"]["proposed_members"][key] == {"join": []}
    tab.change(joins(key, *ticked))
    assert tab.submit()
    assert home.states(key) == [(9, "new")] + [(11, "new")] * (11 in ticked)
    assert drawn(home.open(), key) == sorted({9, *ticked})


@GAPS
@pytest.mark.parametrize("ticked", [(), (9, 11)])
def test_a_new_member_kept_after_staff_ignored_them(response_service, gap, ticked):
    """The Family submits on another device, and Staff ignore the person: the
    tab's fresh form leaves them out, and the Family keeps them. They are To
    review again, with their requests."""
    home = Home(response_service)
    key = home.add(9, unchanged=gap)
    tab = Tab(home)
    tab.change(renamed(key))
    home.submit()
    home.decide_person(key, "ignore")
    assert tab.submit() is False
    assert drawn(tab.form, key) is None and key in tab.now["proposed_members"]
    tab.change(joins(key, *ticked))
    assert tab.submit()
    assert home.person(key).decision == "unreviewed"
    assert home.states(key) == [(9, "new")] + [(11, "new")] * (11 in ticked)
    assert drawn(home.open(), key) == sorted({9, *ticked})


@DECISIONS
@pytest.mark.parametrize("undone", [False, True])
@pytest.mark.parametrize("ticked", [(), (9, 11)])
def test_a_kept_new_members_decided_request(response_service, action, undone, ticked):
    """The same with a decision on the request, also one undone meanwhile: the
    request keeps its state, and a Ministry has one request."""
    home = Home(response_service)
    key = home.add(9)
    request = home.request(key, 9)
    home.decide_request(
        request, action, **({"value": "11"} if action == "edit" else {})
    )
    tab = kept_tab(home, key, renamed(key), joins(key, *ticked))
    tab.change(joins(key, *ticked))
    if undone:
        home.decide_request(request, "back_to_review")
    request.refresh_from_db()
    before = (request.state, request.outcome, request.version)
    assert tab.submit()
    request.refresh_from_db()
    assert (request.state, request.outcome, request.version) == before
    # The Edit already carries the request to Ushers (11).
    asks_more = 11 in ticked and action != "edit"
    assert home.states(key) == [(9, request.state)] + [(11, "new")] * asks_more


# --- What Staff are told ------------------------------------------------------


IGNORED = "Withdrawn: New Member ignored"


def test_what_staff_see_when_the_person_was_ignored(response_service):
    """The Family withdrew nothing and unticked nothing, and no line says so, not
    even after the Ignore is undone."""
    home = Home(response_service)
    key = home.add(9, 11, unchanged=1)
    home.decide_request(home.request(key, 11), "accept")
    home.decide_person(key, "ignore")
    home.submit()
    assert home.words(key) == [IGNORED]
    assert home.words(key, "all") == ["Accepted"]
    home.decide_person(key, "back_to_review")
    home.submit()
    assert home.words(key) == [IGNORED]
    assert home.words(key, "all") == ["Accepted"]


def test_what_staff_see_when_the_family_withdrew(response_service):
    """Unticking a Ministry, and removing the person, are the Family's own."""
    home = Home(response_service)
    key, gone = home.add(9, 11), home.add(9, 11)
    home.decide_request(home.request(gone, 11), "accept")
    home.submit(joins(key, 11), removed(gone))
    assert home.words(key) == ["Withdrawn by Family"]
    assert home.words(gone) == ["Withdrawn by Family"]
    (line,) = home.words(gone, "all")
    assert "Family unticked" in line
    # A later Ignore does not change what the Family did.
    home.decide_person(key, "ignore")
    home.submit()
    assert home.words(key) == ["Withdrawn by Family", IGNORED]


def test_an_entered_new_members_request_is_not_unticked(response_service):
    """Later forms do not have the person, which unticks nothing."""
    home = Home(response_service)
    key = home.add(9)
    home.decide_request(home.request(key, 9), "accept")
    home.decide_person(key, "enter")
    home.submit()
    assert home.words(key, "all") == ["Accepted"]


# --- A decision undone while the form is open ---------------------------------


def asked(home, who, gap=0):
    """A person who asks to join Food pantry, and the request."""
    if who == "member":
        home.submit(joins(MEMBER, 9))
        for _ in range(gap):
            home.submit()
        key = MEMBER
    else:
        key = home.add(9, unchanged=gap)
    return key, home.request(key, 9)


def decide_and_undo(home, request, action):
    """Staff decide, the Family opens its form, and Staff undo it; the form."""
    home.decide_request(
        request, action, **({"value": "11"} if action == "edit" else {})
    )
    form = home.open()
    home.decide_request(request, "back_to_review")
    request.refresh_from_db()
    return form


@WHO
@DECISIONS
@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_a_decision_undone_while_the_form_is_open(response_service, who, action, live):
    """The form left as drawn leaves the request as Staff left it, and the next
    form shows it as the Family's own again."""
    home = Home(response_service, live=live)
    key, request = asked(home, who, gap=1)
    form = decide_and_undo(home, request, action)
    shows = {"accept": [9], "edit": [11], "ignore": []}[action]
    assert drawn(form, key) == shows
    home.send(form)
    before = (request.state, request.version)
    request.refresh_from_db()
    assert (request.state, request.version) == before
    assert home.states(key) == [(9, "in_progress")]
    form = home.open()
    assert drawn(form, key) == [9]
    home.send(form)
    assert home.states(key) == [(9, "in_progress")]


@WHO
@DECISIONS
def test_a_form_opened_after_the_undo(response_service, who, action):
    """It shows the request as the Family's own, and unticking withdraws it."""
    home = Home(response_service)
    key, request = asked(home, who, gap=1)
    decide_and_undo(home, request, action)
    form = home.open()
    assert drawn(form, key) == [9]
    home.send(form, joins(key))
    assert home.states(key) == [(9, "cancelled")]


@WHO
@pytest.mark.parametrize("action", ["edit", "ignore"])
def test_the_family_asks_again_after_the_undo(response_service, who, action):
    """Choosing the Family's own Ministry replaces the undone request, and the
    new one keeps its place in Staff's work."""
    home = Home(response_service)
    key, request = asked(home, who)
    form = decide_and_undo(home, request, action)
    home.send(form, joins(key, 9))
    assert home.states(key) == [(9, "superseded"), (9, "in_progress")]


@WHO
def test_the_new_request_keeps_an_assignee(response_service, who):
    """A request assigned before #552 can still be open with its assignee."""
    home = Home(response_service)
    key, request = asked(home, who)
    form = decide_and_undo(home, request, "ignore")
    home.assign(request)
    assert request.assignee_id == home.admin
    home.send(form, joins(key, 9))
    assert home.states(key) == [(9, "superseded"), (9, "assigned")]
    assert home.request(key, 9).assignee_id == home.admin


@GAPS
@pytest.mark.parametrize("again", [False, True])
def test_a_request_to_leave_undone_while_the_form_is_open(response_service, gap, again):
    """The same for leaving a Ministry: left as drawn it stays, and chosen again
    the Family's new request takes its place."""
    home = Home(response_service)
    home.submit(leaves)
    for _ in range(gap):
        home.submit()
    form = decide_and_undo(home, home.request(MEMBER, 4), "ignore")
    assert form["ministries"]["members"][MEMBER]["leave"] == []
    home.send(form, *([leaves] if again else []))
    expected = [(4, "superseded")] * again + [(4, "in_progress")]
    assert home.states(MEMBER) == expected
    assert home.open()["ministries"]["members"][MEMBER]["leave"] == [4]


# --- A request the parish added -----------------------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_the_familys_request_replaces_an_open_one_the_parish_added(
    response_service, live
):
    """Staff reopen it while the form is open, and the Family asks for the same
    Ministry. Only the Family's is open then, and only it is withdrawn later."""
    home = Home(response_service, live=live)
    home.submit()
    request = home.add_request(9)
    home.decide_request(request, "back_to_review")
    form = decide_and_undo(home, request, "ignore")
    assert drawn(form, MEMBER) == []
    home.send(form, joins(MEMBER, 9))
    assert home.states(MEMBER) == [(9, "superseded"), (9, "in_progress")]
    assert not home.request(MEMBER, 9).parish_added
    home.submit(joins(MEMBER))
    assert home.states(MEMBER) == [(9, "superseded"), (9, "cancelled")]
    # Nothing is left in the way of adding it again.
    home.add_request(9)


def test_a_request_the_parish_added_is_never_withdrawn(response_service):
    """Left as drawn, or unticked, it stays with Staff."""
    home = Home(response_service)
    home.submit()
    request = home.add_request(9)
    home.decide_request(request, "back_to_review")
    home.send(decide_and_undo(home, request, "ignore"))
    assert home.states(MEMBER) == [(9, "in_progress")]
    home.submit(joins(MEMBER))
    assert home.states(MEMBER) == [(9, "in_progress")]


@WHO
def test_both_ministries_of_an_undone_edit(response_service, who):
    """The Family's own replaces the undone request, and the reviewer's is a
    request of its own."""
    home = Home(response_service)
    key, request = asked(home, who)
    form = decide_and_undo(home, request, "edit")
    home.send(form, joins(key, 9, 11))
    assert home.states(key) == [(9, "superseded"), (9, "in_progress"), (11, "new")]


@WHO
def test_an_undone_edit_the_family_turns_down(response_service, who):
    """Unticking the Ministry the form showed withdraws the request."""
    home = Home(response_service)
    key, request = asked(home, who)
    form = decide_and_undo(home, request, "edit")
    home.send(form, joins(key))
    assert home.states(key) == [(9, "cancelled")]


@WHO
@pytest.mark.parametrize("action", ["accept", "ignore"])
def test_one_ministry_for_two_requests(response_service, who, action):
    """Staff edit Food pantry into Ushers while the Family also chooses Ushers.
    Ushers stays chosen, so both requests stay as Staff left them."""
    home = Home(response_service)
    key, edited = asked(home, who)
    form = home.open()
    home.decide_request(edited, "edit", value="11")
    home.send(form, joins(key, 9, 11))
    home.decide_request(home.request(key, 11), action)
    form = home.open()
    # The form lists it once for each request that is not Ignored (#3312).
    assert drawn(form, key) == ([11, 11] if action == "accept" else [11])
    home.send(form, joins(key, 11))
    assert home.states(key) == [(9, "resolved"), (11, "resolved")]
    home.submit(joins(key))
    ignored = [(11, "resolved")] if action == "ignore" else [(11, "cancelled")]
    assert home.states(key) == [(9, "cancelled"), *ignored]


# --- What the database still refuses ------------------------------------------


@WHO
@DECISIONS
def test_a_request_the_family_changed_must_be_reconciled(
    response_service, monkeypatch, who, action
):
    """With no Ministry work derived, the form left as drawn is stored and a
    changed one is refused, whatever decision the form showed."""
    home = Home(response_service)
    key, request = asked(home, who)
    form = decide_and_undo(home, request, action)
    monkeypatch.setattr(submission, "derive_ministry_requests", lambda *_: [])
    changed = joins(key, 9) if action == "ignore" else joins(key)
    match = "atomic derived work" if action == "ignore" else "must reconcile earlier"
    with pytest.raises(IntegrityError, match=match):
        home.send(form, changed)
    assert home.states(key) == [(9, "in_progress")]
    home.send(home.open())


@WHO
def test_a_request_the_form_never_showed_must_be_reconciled(
    response_service, monkeypatch, who
):
    """An open request without a shown item is not left as shown."""
    home = Home(response_service)
    key, _ = asked(home, who)
    with monkeypatch.context() as patch:
        patch.setattr(reviewed, "ministry_entries", lambda *_: [])
        form = home.open()
    assert drawn(form, key) == []
    monkeypatch.setattr(submission, "derive_ministry_requests", lambda *_: [])
    with pytest.raises(IntegrityError, match="must reconcile earlier"):
        home.send(form)
    assert home.states(key) == [(9, "new")]


def in_scope(response, key, **forged):
    """The SQL rule for a response, some of whose columns are ``forged``."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {SCOPE}(jsonb_populate_record(response,%s::jsonb),%s)"
            " FROM stewardship_submission response WHERE id=%s",
            [json.dumps(forged), key, response.pk],
        )
        return cursor.fetchone()[0]


def test_the_rule_is_for_this_familys_own_new_member(response_service):
    """Not for another Family, campaign, mode, rehearsal or configuration, a
    person nobody added, a Member, or a later person's change."""
    home = Home(response_service)
    key = home.add(9, unchanged=2)
    response = home.submit()
    assert in_scope(response, key)
    assert proposed_in_scope(response, [key, MEMBER]) == {key}
    other = "00000000-0000-4000-8000-000000000001"
    for column in (
        "family_id",
        "campaign_id",
        "rehearsal_epoch_id",
        "configuration_id",
    ):
        assert not in_scope(response, key, **{column: other}), column
    assert not in_scope(response, key, mode="test")
    assert not in_scope(response, key, family_version=1)
    assert not in_scope(response, key, reviewed_view=False)
    assert not in_scope(response, key, shown_items=[])
    assert not in_scope(response, other)
    assert not in_scope(response, MEMBER)
    # A form that left the person out speaks for them only while they are ignored.
    left_out = {
        "shown_items": [entry | {"shown": "baseline"} for entry in response.shown_items]
    }
    nobody = {"answers": response.answers | {"proposed_members": {}}}
    assert not in_scope(response, key, **left_out, **nobody)
    home.decide_person(key, "ignore")
    assert in_scope(response, key, **left_out, **nobody)
    # Nor does it when the response sends them again.
    assert not in_scope(response, key, **left_out)


def test_a_new_member_already_withdrawn_is_out_of_the_rule(response_service):
    """The response that removes the person covers them; the next does not, even
    if Staff had entered them, when a change says they were taken back (#3292)."""
    home = Home(response_service)
    key, entered = home.add(9, unchanged=1), home.add(11, unchanged=1)
    form = home.open()
    home.decide_person(entered, "enter")
    response = home.send(form, removed(key), removed(entered))
    assert in_scope(response, key) and not in_scope(response, entered)
    assert home.person(entered).submitted_value is None
    for _ in range(2):
        response = home.submit()
        assert not in_scope(response, key) and not in_scope(response, entered)
    assert home.states(entered) == [(11, "new")]


def test_the_database_refuses_to_withdraw_what_is_out_of_the_rule(
    response_service, monkeypatch
):
    """A response cannot withdraw an entered New Member's request: their later
    form does not have the person."""
    home = Home(response_service)
    key = home.add(9, unchanged=1)
    home.decide_person(key, "enter")
    monkeypatch.setattr(
        ministry_requests, "proposed_in_scope", lambda _, keys: frozenset(keys)
    )
    with pytest.raises(IntegrityError, match="informed new final response"):
        home.submit()
    assert home.states(key) == [(9, "new")]


# --- The migration's own check ------------------------------------------------


def frozen(name):
    """A function's statement in the frozen file."""
    return re.search(
        rf"^CREATE OR REPLACE FUNCTION public\.{name}\(.*?^\$\$;", FROZEN, re.M | re.S
    )[0]


@pytest.mark.parametrize("stale", ["scope", "complete", "rights", "trigger"])
def test_the_migrations_check_refuses_a_stale_schema(stale):
    """0246's DO block passes on the installed schema, and fails over either
    earlier function, changed rights or a disabled trigger."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    scope = frozen(SCOPE)
    broken = {
        "scope": scope.replace(" OR proposal.decision='ignored'", ""),
        "complete": definition_before("0246", COMPLETE),
        "rights": f"ALTER FUNCTION public.{COMPLETE}() SECURITY DEFINER",
        "trigger": "ALTER TABLE public.stewardship_submission"
        f" DISABLE TRIGGER {COMPLETE.removesuffix('_v1')}",
    }[stale]
    assert broken != scope
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(broken)
        with (
            pytest.raises(DatabaseError, match="Migration 0246"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
