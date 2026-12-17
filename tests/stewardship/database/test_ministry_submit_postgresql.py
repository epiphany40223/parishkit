"""A Family's submit changes only the Ministry requests it changed (#3307).

The review pipeline spec's rule ("Ministry requests at a submit") over the real
form, with Staff's services. ``test_ministry_submit_replay_postgresql`` compares
the rows with the model after every step of the issues' cases and of random
sequences. Here are the parts the model does not have: what the page does with a
fresh form, what Staff read, the lists, a form open across the upgrade, the
database's guards and the migration's own check.
"""

import re
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports import ministry_followup_views
from parishkit.stewardship.reports.ministry_followup_views import _row_name
from parishkit.stewardship.reports.ministry_worklist import WorklistQuery, read_rows
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses import ministry_requests, reviewed
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import member
from .auth_builders import signed_in
from .census_decisions import decide, mark
from .earlier_guards import REPLACED_BY_0250, definition_before
from .household_reports import DECEASED, MOVED, NEW, Household, add_person, died, moved
from .household_reports import MEMBER as GONE
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    ministry_source,
    post,
    respond,
    revisit,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_member_request_authority_postgresql import restart_rehearsal
from .test_ministry_reports_postgresql import actor
from .test_ministry_review_postgresql import decide as decide_ministry
from .test_ministry_review_postgresql import drawn_at
from .test_open_form_postgresql import open_form, redeem
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0250_ministry_submit_rule.sql"
).read_text(encoding="utf-8")
BOTH = pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])

# --- The Family and Staff ----------------------------------------------------

# Every step is a real one: the form over HTTP on the restricted web login, and
# Staff's decisions through the services of Census changes and Ministry requests.
# The campaign offers Choir (4), which Member 3 is in, and Food pantry (9), Ushers
# (11) and Greeters (12), which nobody is in.
MEMBER = "3"


def group(who):
    """The answers' group of a Member's DUID or a New Member's key."""
    return "members" if who.isdecimal() else "proposed_members"


def source(first_name="Pat", rosters=(), members=(), missing=()):
    """ParishSoft's data, with Member 3's first name as given, ``members`` beside
    them but for the ``missing`` ones, and ``rosters``: the other Ministries it
    lists each Member in, by key."""
    data, rosters = ministry_source(), dict(rosters)
    (role,) = data.ministry_type_memberships[4]["membership"]
    for ministry, name in ((9, "Food pantry"), (11, "Ushers"), (12, "Greeters")):
        data.ministry_types[ministry] = {"id": ministry, "name": name}
        data.ministry_type_memberships[ministry] = {
            "membership": [
                role | {"memberId": int(key)}
                for key, listed in sorted(rosters.items())
                if ministry in listed and key not in missing
            ]
        }
    data.members[3]["firstName"] = first_name
    for key in set(members) - set(missing):
        data.members[int(key)] = deepcopy(data.members[3]) | {
            "memberDUID": int(key),
            "firstName": f"Member {key}",
            "memberType": "Child",
        }
    return data


def joins(who, *ministries):
    """A change that sets which Ministries ``who`` asks to join."""

    def apply(answers):
        """Leave a Member's request to leave a Ministry as drawn."""
        answers["ministries"][group(who)][who]["join"] = sorted(ministries)

    return apply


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

    def __init__(self, harness, *, live=True, members=()):
        self.members, self.names = members, 0
        snapshot, claim = prepare(source(members=members))
        harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)
        configure(harness, selected=(4, 9, 11, 12))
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

    def add(self, *ministries):
        """Add a New Member who asks to join ``ministries``; their key."""
        key = str(uuid4())
        self.submit(added(key, *ministries))
        return key

    # --- ParishSoft and Staff ---

    def refresh(self, rosters=(), missing=()):
        """A refresh that brings ``rosters`` and leaves out the ``missing`` Members
        (``source``). Member 3's first name is new each time, so a form drawn before
        it is answered with a fresh form to review."""
        self.names += 1
        data = source(f"Pat{self.names}", rosters, self.members, missing)
        snapshot, claim = prepare(data)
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

    def add_request(self, ministry, action="join", member=MEMBER):
        """Staff add a request for a Member, which starts accepted."""
        decide_ministry(
            self.harness,
            self.staff,
            "add",
            fields={
                "value_member": [member],
                "value_ministry": [str(ministry)],
                "value_action": [action],
            },
        )
        return MinistryRequest.objects.filter(parish_added=True).latest("created_at")

    # --- What is stored and drawn ---

    def states(self, who):
        """Each request of ``who``, oldest first, as (Ministry, state)."""
        return list(
            MinistryRequest.objects.filter(entity_key=who)
            .order_by("ministry_duid", "submission__family_version")
            .values_list("ministry_duid", "state")
        )

    def stages(self):
        """The stage Ministry requests lists each request at."""
        campaign = self.harness.campaign.pk
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            rows = read_rows(
                campaign, WorklistQuery(), self.staff, scope=counted_now(campaign)
            )["rows"]
        return {str(row["id"]): row["placement"].stage.value for row in rows}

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


# --- A New Member Staff ignored or entered -------------------------------------


@BOTH
def test_ignoring_a_new_member_leaves_their_requests(response_service, live):
    """The Family's submits change none of them, and nothing is lost if Staff undo
    the Ignore (``test_ignored_member_requests_postgresql`` has the rest)."""
    home = Home(response_service, live=live)
    key = home.add(9, 11)
    home.submit()
    home.decide_person(key, "ignore")
    home.submit()
    home.submit()
    assert home.states(key) == [(9, "new"), (11, "new")]
    assert list(home.stages().values()) == ["history"] * 2
    home.decide_person(key, "back_to_review")
    assert list(home.stages().values()) == ["to_review"] * 2
    home.decide_request(home.request(key, 11), "ignore")
    form = home.open()
    assert drawn(form, key) == [9]
    home.send(form, joins(key))
    assert home.states(key) == [(9, "cancelled"), (11, "resolved")]


def test_an_entered_new_member_is_never_lost(response_service):
    """Staff undo Entered by hand, while a form without the person is open and after
    later submits (#3315). The next form shows them again, with their requests."""
    home = Home(response_service)
    key = home.add(9)
    for submits in (0, 2):
        home.decide_person(key, "enter")
        for _ in range(submits):
            home.submit()
        form = home.open()
        assert drawn(form, key) is None
        home.decide_person(key, "back_to_review", note="Not typed yet")
        home.send(form)
        assert home.person(key).execution == "pending"
        assert drawn(home.open(), key) == [9]
    home.submit(removed(key))
    # Staff may have typed the person before the undo, so they are told (#3292).
    assert home.person(key).submitted_value is None
    assert home.states(key) == [(9, "cancelled")]


def kept_tab(home, key, *changes):
    """The Family edits the person, Staff enter them and a refresh comes: the tab
    is answered with a form that lacks the person, and keeps them."""
    tab = Tab(home)
    tab.change(*changes)
    home.decide_person(key, "enter")
    home.refresh()
    assert tab.submit() is False
    assert drawn(tab.form, key) is None and key in tab.now["proposed_members"]
    return tab


@pytest.mark.parametrize("ticked", [(), (9, 11)])
def test_a_new_member_the_tab_keeps(response_service, ticked):
    """The page sends the person with no Ministry ticked. Nobody unticked one, so
    each request stays with Staff, also when the Family ticks it again."""
    home = Home(response_service)
    key = home.add(9)
    tab = kept_tab(home, key, renamed(key))
    assert tab.now["ministries"]["proposed_members"][key] == {"join": []}
    tab.change(joins(key, *ticked))
    assert tab.submit()
    assert home.states(key) == [(9, "new")] + [(11, "new")] * (11 in ticked)
    assert drawn(home.open(), key) == sorted({9, *ticked})


def test_a_kept_new_member_replaces_an_undone_entry(response_service):
    """Staff entered the person, the Family submitted without them on another device,
    and Staff undo the entry: the person's change is open on an earlier response. The
    tab that kept them sends them again, and one open change is left."""
    home = Home(response_service)
    key = home.add(9)
    tab = Tab(home)
    tab.change(renamed(key))
    home.decide_person(key, "enter")
    home.submit()
    assert tab.submit() is False and key in tab.now["proposed_members"]
    home.decide_person(key, "back_to_review", note="Not typed yet")
    assert tab.submit()
    changes = ProposedChange.objects.filter(entity_key=key)
    assert sorted(changes.values_list("execution", flat=True)) == [
        "pending",
        "superseded",
    ]
    assert home.person(key).submitted_value["first_name"] == "Renamed"
    assert home.states(key) == [(9, "new")]


# --- A report Staff mark Entered, or undo, while a form is open -----------------


def enter_then_undo(home, name):
    """Open a tab, let Staff mark the report Entered and give the tab; then the same
    with the mark undone."""
    tab = Tab(home)
    home.enter(name)
    yield tab, "resolved_external"
    tab = Tab(home)
    home.decide(name, "back_to_review", note="Not typed yet")
    yield tab, "pending"


@pytest.mark.parametrize("name", [MOVED, DECEASED])
def test_a_form_without_the_census_drawn_with_another_household(response_service, name):
    """Without the census, a form has a reported Member only while the report is marked
    Entered. A submit of a form drawn before the mark changed was refused each time
    (#3336). It gets a fresh form, which keeps the Family's other choices."""
    home = Household(response_service).begin(live=False)
    home.answer(moved if name == MOVED else died())
    configure(home.harness, census=False)
    for tab, execution in enter_then_undo(home, name):
        had = drawn(tab.form, GONE) is not None
        assert had is (execution == "pending")
        wanted = [] if had else [9]
        tab.change(joins(MEMBER, *wanted))
        if had:
            tab.change(joins(GONE, 9))
        responses = Submission.objects.count()
        assert tab.submit() is False
        # Nothing is stored, and the form has the household as it is now.
        assert Submission.objects.count() == responses
        assert (drawn(tab.form, GONE) is not None) is not had
        assert tab.now["ministries"]["members"][MEMBER]["join"] == wanted
        assert tab.submit()
        assert home.last(name).execution == execution
        assert list(MinistryRequest.objects.values_list("entity_key", "state")) == [
            (MEMBER, "cancelled" if had else "new")
        ]


@pytest.mark.parametrize(
    ("name", "census"), [(MOVED, True), (DECEASED, True), (NEW, True), (NEW, False)]
)
def test_a_form_whose_people_stay_is_accepted(response_service, name, census):
    """With the census the form says itself who moved, died or is new, and without it
    a New Member is never on it. The change stays as Staff left it."""
    home = Household(response_service).begin(live=False)
    home.answer({MOVED: moved, DECEASED: died(), NEW: add_person}[name])
    configure(home.harness, census=census)
    for tab, execution in enter_then_undo(home, name):
        tab.change(joins(MEMBER, 9))
        assert tab.submit()
        assert home.last(name).execution == execution
        assert MinistryRequest.objects.get().entity_key == MEMBER


# --- What Staff are told ------------------------------------------------------


def test_what_staff_see(response_service):
    """Unticking and removing are the Family's own. A form without the person
    unticks nothing, and a request the Family can't take back says what it did."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9, 11))
    ignored, gone = home.add(9), home.add(9, 11)
    for request in (
        home.request(MEMBER, 11),
        home.request(ignored, 9),
        home.request(gone, 11),
    ):
        home.decide_request(request, "accept")
    home.decide_request(home.request(MEMBER, 11), "entered_by_hand")
    home.decide_person(ignored, "ignore")
    home.submit(joins(MEMBER), removed(gone))
    assert home.words(MEMBER) == ["Withdrawn by Family"]
    (line,) = home.words(MEMBER, "entered_by_hand")
    assert "Family unticked" in line
    assert home.words(ignored) == ["Set aside: this New Member is Ignored"]
    assert home.words(gone) == ["Withdrawn by Family"] * 2


def test_staff_act_on_a_request_a_newer_one_used_to_hide(response_service):
    """Food pantry edited to Ushers stands beside a newer request for Food pantry:
    both are in the list with all their icons, and either can go back to review
    (#3325)."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9))
    edited = home.request(MEMBER, 9)
    home.decide_request(edited, "edit", value="11")
    form = home.open()
    assert drawn(form, MEMBER) == [11]
    home.send(form, joins(MEMBER, 9, 11))
    assert home.states(MEMBER) == [(9, "resolved"), (9, "new")]
    assert drawn(home.open(), MEMBER) == [9, 11]
    stages = home.stages()
    assert stages[str(edited.pk)] == "to_enter_by_hand"
    assert stages[str(home.request(MEMBER, 9).pk)] == "to_review"
    assert home.words(MEMBER, "to_enter_by_hand") == ["Accepted (edited)"]
    home.decide_request(edited, "back_to_review")
    assert home.states(MEMBER) == [(9, "in_progress"), (9, "new")]


def test_an_older_request_keeps_its_stage(response_service, monkeypatch):
    """Two requests for Food pantry, as an Edit undone leaves them. The older one is
    listed at its own stage with its undo when Staff ignore it, and when a refresh
    confirms it; its name tells it from the newer one's."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9))
    older = home.request(MEMBER, 9)
    home.decide_request(older, "edit", value="11")
    home.submit(joins(MEMBER, 9, 11, 12))
    newer = home.request(MEMBER, 9)

    def listed(stage):
        """The names and pressed icons of the rows at a stage, by request."""
        return {
            key: (row["name"], [i["undo"] for i in row["icons"] if i["undo"]])
            for key, row in drawn_at(home.harness, home.staff, stage).items()
        }

    def named(request):
        """The name a notice gives a request."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return _row_name(home.harness.campaign.pk, home.staff, request.pk)

    pantry = named(newer).removesuffix(" (join)")
    assert pantry.endswith(" — Food pantry")
    assert named(older) == f"{pantry} (edited into Ushers)"
    home.decide_request(older, "back_to_review")
    # The test's clock stands still, so either can be the first.
    assert {named(older), named(newer)} == {
        f"{pantry} (join, 1 of 2 by date)",
        f"{pantry} (join, 2 of 2 by date)",
    }
    single = home.request(MEMBER, 12)
    assert listed("to_review").keys() == {str(row.pk) for row in (older, newer, single)}
    # Each is read by its id, never with the whole list (seconds on a large site).
    reads = []
    with monkeypatch.context() as patch:
        page = ministry_followup_views.followup_page
        patch.setattr(
            ministry_followup_views,
            "followup_page",
            lambda *args, **options: reads.append(options) or page(*args, **options),
        )
        named(newer)
        named(single)
    assert [read.keys() for read in reads] == [{"request_id"}] * 3
    home.decide_request(older, "ignore")
    name, undo = listed("ignored")[str(older.pk)]
    assert name == named(older) and undo
    assert listed("history") == {}
    home.decide_request(older, "back_to_review")
    home.decide_request(older, "edit", value="11")
    home.decide_request(older, "entered_by_hand")
    home.refresh({MEMBER: (11,)})
    name, undo = listed("confirmed")[str(older.pk)]
    assert name == named(older) and undo
    home.decide_request(older, "back_to_review", note="Not entered yet")
    assert home.stages()[str(older.pk)] == "to_enter_by_hand"


@BOTH
def test_a_notice_names_the_request(response_service, live):
    """One of a rehearsal too, whose answers are the ones the page lists."""
    home = Home(response_service, live=live)
    home.submit(joins(MEMBER, 9))
    request = home.request(MEMBER, 9)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        name = _row_name(home.harness.campaign.pk, home.staff, request.pk)
    assert name is not None and " — Food pantry" in name


def unable(answers):
    """A change that checks "Cannot participate" for Member 3, as the page sends
    it: every current Ministry is left and none joined."""
    answers["ministries"]["members"][MEMBER] = {"join": [], "leave": [4]}
    answers["service"] = {
        "members": {MEMBER: {"cannot_serve": True}},
        "proposed_members": {},
    }


@BOTH
@pytest.mark.parametrize("decision", ["ignore", "edit"])
def test_cannot_participate_left_checked_asks_nothing_again(
    response_service, live, decision
):
    """The page sends a leave for each current Ministry while the box is checked. An
    unchanged submit keeps what Staff ignored or edited; unchecking withdraws what
    the form shows, and checking it again asks again."""
    home = Home(response_service, live=live)
    home.submit(unable)
    (request,) = MinistryRequest.objects.filter(entity_key=MEMBER)
    home.decide_request(
        request, decision, **({"value": "9"} if decision == "edit" else {})
    )
    for _ in range(2):
        form = home.open()
        assert form["service"]["members"][MEMBER]["cannot_serve"] is True
        home.send(form, unable)
        assert home.states(MEMBER) == [(4, "resolved")]
    home.submit()
    home.submit(unable)
    states = [(4, "superseded"), (4, "new")]
    if decision == "edit":
        # Leaving Food pantry, which the Member is not in, is not on the form.
        states = [(4, "resolved"), (4, "new")]
    assert home.states(MEMBER) == states


def test_each_rehearsal_has_its_own_requests(response_service):
    """A new rehearsal's forms show, and its submits end, none of the last one's
    requests, also for a New Member with the same key."""
    home = Home(response_service, live=False)
    key = str(uuid4())
    home.submit(joins(MEMBER, 9, 11), added(key, 9, 12))
    home.decide_request(home.request(MEMBER, 9), "edit", value="12")
    earlier = MinistryRequest.objects.order_by("pk")
    before = list(earlier.values())
    restart_rehearsal(home.harness)
    home.submit(joins(MEMBER, 9), added(key, 9))
    form = home.open()
    assert drawn(form, MEMBER) == [9] and drawn(form, key) == [9]
    home.send(form, joins(MEMBER), removed(key))
    old = [row["id"] for row in before]
    assert list(earlier.filter(pk__in=old).values()) == before
    assert list(earlier.exclude(pk__in=old).values_list("state", flat=True)) == [
        "cancelled",
        "cancelled",
    ]


def test_a_form_staff_fill_in_is_judged_the_same(response_service, google):
    """Open form submits as the Family does: one choice unticked, one left and one
    ticked, with Staff's decisions made while it was open."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9, 11))
    browser, _ = signed_in()
    family = home.request(MEMBER, 9).submission.family_id
    _, secret = open_form(browser, family)
    assert redeem(browser, secret).status_code == 302
    staff = replace(home.harness, client=browser)
    with web_login():
        form = load_form(staff)
    home.decide_request(home.request(MEMBER, 11), "ignore")
    with web_login():
        answers = answers_for(form)
        joins(MEMBER, 11, 12)(answers)
        response = respond(staff, form, answers)
    assert response.entered_by_id is not None
    assert home.states(MEMBER) == [(9, "cancelled"), (11, "resolved"), (12, "new")]


# --- A form drawn by the earlier release ---------------------------------------


def test_a_form_open_across_the_upgrade(response_service, monkeypatch):
    """The earlier release also recorded a request it drew nothing for: an Ignored
    one, and one of a New Member whom Staff had entered. Such a form shows neither,
    so its submit leaves both, and ticking again what Staff ignored works."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9, 11))
    key = home.add(9)
    for ministry in (9, 11):
        home.decide_request(home.request(MEMBER, ministry), "ignore")
    home.decide_person(key, "enter")
    entries = reviewed.ministry_entries

    def earlier(*args):
        """The entries the earlier release adds."""
        return entries(*args) + [
            {
                "stream": "ministry",
                "entity": row.entity_kind,
                "key": row.entity_key,
                "ministry": row.ministry_duid,
                "action": row.action,
                "item": str(row.pk),
                "version": row.version,
                "decision": None,
                "shown": "family" if row.entity_key == key else "baseline",
            }
            for row in MinistryRequest.objects.all()
        ]

    with monkeypatch.context() as patch:
        patch.setattr(reviewed, "ministry_entries", earlier)
        form = home.open()
    assert drawn(form, MEMBER) == [] and drawn(form, key) is None
    home.send(form)
    assert home.states(MEMBER) == [(9, "resolved"), (11, "resolved")]
    assert home.states(key) == [(9, "new")]
    with monkeypatch.context() as patch:
        patch.setattr(reviewed, "ministry_entries", earlier)
        form = home.open()
    home.send(form, joins(MEMBER, 9))
    assert home.states(MEMBER) == [(9, "superseded"), (9, "new"), (11, "resolved")]
    assert home.states(key) == [(9, "new")]


# --- What the database still refuses, and what it no longer does ----------------


def misjudged(monkeypatch, withdraw=(), make=()):
    """A rule that ends the requests at ``withdraw`` and makes ``make``. The guard's
    refusal is raised, not kept out of the response (``test_kept_response_postgresql``
    has that)."""
    monkeypatch.setattr(ministry_requests, "refused_by_guard", lambda error: False)
    monkeypatch.setattr(
        ministry_requests, "judge", lambda *_, **__: (set(withdraw), set(make))
    )


@pytest.mark.parametrize("what", ["entered", "parish", "confirmed"])
def test_the_guard_keeps_work_that_is_not_the_familys(
    response_service, monkeypatch, what
):
    """A fault in the rule cannot end an Entered or Confirmed request, or a decided
    one the parish added."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9))
    if what == "parish":
        request = home.add_request(11)
    else:
        request = home.request(MEMBER, 9)
        home.decide_request(request, "accept")
        home.decide_request(request, "entered_by_hand")
        if what == "confirmed":
            home.refresh({MEMBER: (9,)})
            assert home.stages()[str(request.pk)] == "confirmed"
    form = home.open()
    misjudged(monkeypatch, withdraw=[1 if what == "parish" else 0])
    # One the parish added can only be withdrawn by Staff, so the guard reads that.
    refusal = "informed new final response|requires its paired history"
    with pytest.raises(IntegrityError, match=refusal):
        home.send(form)
    request.refresh_from_db()
    assert request.state == "resolved"


def test_the_guard_wants_a_new_request_in_the_answers(response_service, monkeypatch):
    """A fault in the rule cannot invent a request."""
    home = Home(response_service)
    form = home.open()
    misjudged(monkeypatch, make=[("join", 9)])
    with pytest.raises(IntegrityError, match="in-flight final answer"):
        home.send(form)


def test_only_a_response_in_flight_ends_a_request(response_service):
    """Not one already stored, nor with a successor for somebody else."""
    home = Home(response_service)
    home.submit(joins(MEMBER, 9, 11))
    pantry, ushers = home.request(MEMBER, 9), home.request(MEMBER, 11)
    home.submit()
    for values in (
        {"state": "cancelled"},
        {"state": "superseded", "superseded_by": ushers},
    ):
        with (
            pytest.raises(IntegrityError, match="informed new final response"),
            web_login(),
            work_transaction(),
        ):
            MinistryRequest.objects.filter(pk=pantry.pk).update(
                version=pantry.version + 1, **values
            )


def test_a_choice_left_without_a_request_is_logged_not_refused(
    response_service, monkeypatch, caplog
):
    """The response is kept, and the log names the step."""
    home = Home(response_service)
    form = home.open()
    misjudged(monkeypatch)
    response = home.send(form, joins(MEMBER, 9))
    assert response.answers["ministries"]["members"][MEMBER]["join"] == [9]
    assert home.states(MEMBER) == []
    assert any("ministry_submit" in str(vars(record)) for record in caplog.records)


# --- The migration's own check ------------------------------------------------

BROKEN = {name: definition_before("0250", name) for name in REPLACED_BY_0250} | {
    "left behind": "CREATE FUNCTION public.stewardship_ministry_predecessor_v1()"
    " RETURNS integer LANGUAGE sql AS 'SELECT 1'",
    "rights": f"ALTER FUNCTION public.{REPLACED_BY_0250[0]}() SECURITY DEFINER",
    "trigger": "ALTER TABLE public.stewardship_ministry_request"
    " DISABLE TRIGGER stewardship_ministry_request_guard",
}


@pytest.mark.parametrize("stale", BROKEN)
def test_the_migrations_check_refuses_a_stale_schema(stale):
    """0250's DO block passes on the installed schema, and fails over any earlier
    function, changed rights or a disabled trigger."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(BROKEN[stale])
        with (
            pytest.raises(DatabaseError, match="Migration 0250"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
