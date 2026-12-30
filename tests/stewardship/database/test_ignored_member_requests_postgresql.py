"""An ignored New Member's Ministry requests are set aside with them (#3307).

The review pipeline spec's "Requests of an ignored New Member", over the real form,
Staff's services and the pages. ``test_ministry_submit_replay_postgresql`` compares
every list with the model after random steps; here are the refusals, from an old
page, in bulk and in a race, what each reader sees, and the migration's own check.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.accounts.campaign_ministry_changes import impact
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.hub_census import read_hub_census
from parishkit.stewardship.reports.hub_streams import read_member_ministry
from parishkit.stewardship.reports.ministry_contacts import request_contacts
from parishkit.stewardship.reports.ministry_followup import (
    FollowupQuery,
    followup_page,
    my_ministries,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses.census_review import decide_census_changes
from parishkit.stewardship.web.review_worklist import (
    StaleDecision,
    not_recorded,
)
from parishkit.stewardship.workflows import followup, roster
from parishkit.stewardship.workflows.followup import (
    RequestSetAside,
    WorkflowChange,
    update_request,
)
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)
from parishkit.stewardship.workflows.review import undo_entered
from parishkit.stewardship.workflows.roster import set_roster_entered

from .earlier_guards import CONTEXT_BEFORE_0272, definition_before
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide as decide_ministry
from .test_ministry_review_postgresql import drawn_at, stage_choices_of
from .test_ministry_submit_postgresql import Home, drawn, joins, removed, renamed
from .test_policy_postgresql import user
from .test_report_workspace_postgresql import read as get
from .test_response_concurrency_postgresql import contender, wait_for_work_lock

pytestmark = pytest.mark.django_db(transaction=True)

BOTH = pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
ASIDE = "Set aside: this New Member is Ignored"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0251_ignored_member_requests.sql"
).read_text(encoding="utf-8")


def with_leaders(harness):
    """A ``Home`` whose Ministries 4 and 9 have leaders ParishSoft lists."""
    home = object.__new__(Home)
    home.members, home.names = (), 0
    home.harness = setup(harness)
    home.staff = actor(home.harness, {"staff"}, ())
    home.admin = user("admin@example.org").pk
    return home


def web():
    """The web service's own login and grants."""
    return task_login(ServiceRole.WEB, exact=True, reconnect=True)


@BOTH
def test_undoing_the_ignore_brings_each_back_as_it_was(response_service, live):
    """To review, accepted, edited and ignored: each is History's while the person is
    Ignored, whatever the Family submits, and is then as it was. No row changes."""
    home = Home(response_service, live=live)
    key = home.add(4, 9, 11)
    home.decide_request(home.request(key, 9), "accept")
    home.decide_request(home.request(key, 11), "ignore")
    home.decide_request(home.request(key, 4), "edit", value="12")
    before = home.stages()
    rows = list(MinistryRequest.objects.order_by("pk").values())
    home.decide_person(key, "ignore")
    assert set(home.stages().values()) == {"history"}
    if live:
        assert home.words(key) == [ASIDE] * 3
    for _ in range(2):
        form = home.open()
        assert drawn(form, key) is None
        home.send(form)
    assert list(MinistryRequest.objects.order_by("pk").values()) == rows
    home.decide_person(key, "back_to_review")
    assert home.stages() == before
    form = home.open()
    assert drawn(form, key) == [9, 12]
    home.send(form, joins(key, 12))
    assert home.states(key) == [(4, "resolved"), (9, "cancelled"), (11, "resolved")]


def test_the_familys_own_new_answer_brings_them_back(response_service):
    """A form opened before the Ignore still has the person. Removing them there
    withdraws the requests; another name is a new change To review, so they count."""
    home = Home(response_service)
    key, gone = home.add(9), home.add(9)
    form = home.open()
    for person in (key, gone):
        home.decide_person(person, "ignore")

    def rename(answers):
        """Another first name."""
        answers["proposed_members"][key]["first_name"] = "Renamed"

    home.send(form, rename, removed(gone))
    assert home.states(key) == [(9, "new")] and home.states(gone) == [(9, "cancelled")]
    assert home.stages()[str(home.request(key, 9).pk)] == "to_review"


def test_the_newest_change_decides(response_service):
    """The Family renamed the person before the Ignore, which is of that newer
    change: the first one, which nobody ignored, says nothing any more."""
    home = Home(response_service)
    key = home.add(9)
    home.submit(renamed(key))
    home.decide_person(key, "ignore")
    assert home.stages() == {str(home.request(key, 9).pk): "history"}
    assert home.words(key) == [ASIDE]


def test_ignoring_a_removal_sets_nothing_aside(response_service):
    """Staff entered the person, whom the Family then removes on a form it had open.
    To Ignore that notice says no to the removal, not to the person."""
    home = Home(response_service)
    key = home.add(9, 11)
    form = home.open()
    home.decide_request(home.request(key, 11), "ignore")
    home.decide_request(home.request(key, 9), "accept")
    home.decide_request(home.request(key, 9), "entered_by_hand")
    home.decide_person(key, "enter")
    home.send(form, removed(key))
    assert home.person(key).submitted_value is None
    home.decide_person(key, "ignore")
    assert home.stages() == {
        str(home.request(key, 9).pk): "entered_by_hand",
        str(home.request(key, 11).pk): "ignored",
    }


def test_one_entered_in_parishsoft_stays(response_service):
    """It keeps its stage, and its undo, which then sets it aside like the others."""
    home = Home(response_service)
    key = home.add(9, 11)
    entered = home.request(key, 9)
    home.decide_request(entered, "accept")
    home.decide_request(entered, "entered_by_hand")
    home.decide_person(key, "ignore")
    assert home.stages() == {
        str(entered.pk): "entered_by_hand",
        str(home.request(key, 11).pk): "history",
    }
    home.decide_request(entered, "back_to_review", note="Not typed after all")
    assert set(home.stages().values()) == {"history"}
    home.decide_person(key, "back_to_review")
    assert home.stages()[str(entered.pk)] == "to_enter_by_hand"


# --- Nobody decides one -------------------------------------------------------


def test_a_decision_from_an_old_page_is_refused(response_service):
    """Every decision, by Staff and by the Ministry's leader, on its row, in bulk and
    on the request's own page. Nothing of a bulk decision is recorded."""
    home = with_leaders(response_service)
    key = home.add(4, 9)
    pantry = actor(home.harness, {"ministry_leader"}, (9,))
    waiting, accepted = home.request(key, 9), home.request(key, 4)
    other = home.request("3", 9)
    home.decide_request(accepted, "accept")
    home.decide_person(key, "ignore")
    revisions = MinistryWorkflowRevision.objects.count()
    tries = [
        (who, action, [waiting], fields)
        for who in (home.staff, pantry)
        for action, fields in (
            ("accept", {}),
            ("ignore", {}),
            ("edit", {"value": ["4"]}),
        )
    ]
    tries += [
        (home.staff, "back_to_review", [accepted], {}),
        (home.staff, "entered_by_hand", [accepted], {}),
        (home.staff, "accept", [other, waiting], {}),
        (pantry, "accept", [other, waiting], {}),
    ]
    for who, action, targets, fields in tries:
        with pytest.raises(StaleDecision) as raised:
            decide_ministry(home.harness, who, action, *targets, fields=fields)
        assert raised.value.because == "this New Member is Ignored", action
        assert raised.value.name in {f"request {row.pk}" for row in targets[-1:]}
    store = home.harness.service.store
    with web():
        for who in (home.staff, pantry):
            with pytest.raises(RequestSetAside):
                update_request(
                    store,
                    who.identity,
                    waiting.pk,
                    expected_version=waiting.version,
                    request_key=uuid4(),
                    change=WorkflowChange("in_progress", None, "Called"),
                )
        with pytest.raises(RequestSetAside):
            set_roster_entered(
                store,
                home.staff.identity,
                accepted.pk,
                sequence=1,
                entered=True,
                request_key=uuid4(),
            )
    assert MinistryWorkflowRevision.objects.count() == revisions
    assert not MinistryRosterEntry.objects.exists()


def test_a_repeat_of_a_recorded_decision_is_not_refused(response_service):
    """A decision recorded before the Ignore, posted again with its key, gets its
    notice again and writes nothing, for one request and in bulk (#3836). A first
    post is still refused, and so is the key from another person, for another
    request, for a bulk only partly recorded, or with another decision."""
    home = with_leaders(response_service)
    key = home.add(4, 9)
    lead = actor(home.harness, {"ministry_leader"}, (4, 9))
    choir = actor(home.harness, {"ministry_leader"}, (4,))
    one, two = home.request(key, 9), home.request(key, 4)
    other = home.request("3", 9)
    alone, bulk = uuid4(), uuid4()

    def post(who, action, targets, used):
        """A page drawn at the first version, posted with its key."""
        for target in targets:
            target.version = 1
        return decide_ministry(home.harness, who, action, *targets, key=used)

    first = post(home.staff, "accept", [one], alone)
    both = post(lead, "ignore", [two, other], bulk)
    home.decide_person(key, "ignore")
    revisions = MinistryWorkflowRevision.objects.count()
    events = AuditEvent.objects.count()
    assert post(home.staff, "accept", [one], alone) == first
    assert post(lead, "ignore", [two, other], bulk) == both
    for who, action, targets, used in (
        (home.staff, "accept", [one], uuid4()),
        (lead, "ignore", [two, other], uuid4()),
        (lead, "accept", [one], alone),
        (home.staff, "accept", [two], alone),
        (lead, "ignore", [one, two], bulk),
    ):
        with pytest.raises(StaleDecision) as raised:
            post(who, action, targets, used)
        assert raised.value.because == "this New Member is Ignored"
    with pytest.raises(ValueError, match="already bound"):
        post(home.staff, "ignore", [one], alone)
    with pytest.raises(PermissionError):
        post(choir, "accept", [one], alone)
    assert MinistryWorkflowRevision.objects.count() == revisions
    assert AuditEvent.objects.count() == events


def test_a_repeat_on_the_requests_own_page_is_not_refused(response_service):
    """A follow-up save, a mark and its undo recorded before the Ignore, posted
    again with their keys, return what they recorded (#3841). With a new key each
    is still refused, and so is a used key that asks something else."""
    home = with_leaders(response_service)
    key = home.add(4, 9)
    waiting, marked = home.request(key, 9), home.request(key, 4)
    home.decide_request(marked, "accept")
    store, staff = home.harness.service.store, home.staff.identity

    def save(used, notes="Called"):
        """The follow-up form, drawn at the first version."""
        change = WorkflowChange("in_progress", None, notes)
        with web():
            return update_request(
                store,
                staff,
                waiting.pk,
                expected_version=1,
                request_key=used,
                change=change,
            )

    def mark(used, sequence=1):
        """Entered by hand, as the request's first mark."""
        options = dict(sequence=sequence, entered=True, request_key=used)
        with web():
            return set_roster_entered(store, staff, marked.pk, **options)

    def undo(used, sequence=2):
        """Back to review of that mark."""
        options = dict(sequence=sequence, note="Typo", request_key=used)
        with web():
            return undo_entered(store, staff, marked.pk, **options)

    posts = [(post, uuid4()) for post in (save, mark, undo)]
    recorded = [post(used).pk for post, used in posts]
    home.decide_person(key, "ignore")
    events = AuditEvent.objects.count()
    assert [post(used).pk for post, used in posts] == recorded
    for post, used in posts:
        with pytest.raises(RequestSetAside):
            post(uuid4())
        with pytest.raises(ValueError, match="already bound"):
            post(used, "Wrote" if post is save else 3)
    assert AuditEvent.objects.count() == events


def test_the_notice_says_why():
    """ "Changed by someone else" would not say what to do about it."""
    aside = StaleDecision("Pat — Choir", because=RequestSetAside.because)
    assert not_recorded(aside) == (
        "Pat — Choir: not recorded, this New Member is Ignored."
    )
    assert not_recorded(aside, 3) == (
        "None of the 3 was recorded. Pat — Choir: this New Member is Ignored. "
        "Untick it if it is still listed, then choose the button again for the "
        "others."
    )
    changed = not_recorded(StaleDecision("Pat — Choir"))
    assert changed.endswith("changed by someone else.")


def test_the_database_refuses_it_too(response_service, monkeypatch):
    """Even past the application's own check, and only while it is set aside."""
    home = Home(response_service)
    key = home.add(9, 11)
    waiting, accepted = home.request(key, 9), home.request(key, 11)
    home.decide_request(accepted, "accept")
    home.decide_person(key, "ignore")
    for module in (followup, roster):
        monkeypatch.setattr(module, "set_aside", lambda ids: [])
    for request, action, refusal in (
        (waiting, "accept", "lacks current authority"),
        (accepted, "back_to_review", "lacks current authority"),
        (accepted, "entered_by_hand", "Roster entry lacks current"),
    ):
        with pytest.raises(IntegrityError, match=refusal):
            home.decide_request(request, action)
    home.decide_person(key, "back_to_review")
    home.decide_request(waiting, "accept")
    home.decide_request(accepted, "entered_by_hand")


@pytest.mark.parametrize("first", ["ignore", "accept"])
def test_an_accept_meets_the_ignore(response_service, first):
    """Two connections at once: whichever comes second waits. After the Ignore the
    Accept is refused; before it, the accepted request is set aside as accepted."""
    home = Home(response_service)
    key = home.add(9)
    request, change = home.request(key, 9), home.person(key)
    store = home.harness.service.store

    def ignore():
        """Census changes' Ignore of the person."""
        decide_census_changes(
            store,
            home.admin,
            "ignore",
            {change.pk: change.version},
            note="",
            request_key=uuid4(),
        )

    def accept():
        """The request's own page records it done."""
        update_request(
            store,
            home.staff.identity,
            request.pk,
            expected_version=request.version,
            request_key=uuid4(),
            change=WorkflowChange("resolved", "joined", ""),
        )

    acts, ready = {"ignore": ignore, "accept": accept}, Queue()
    # Both connections are the web login, until both are done.
    with web(), ThreadPoolExecutor(max_workers=1) as pool:
        with work_transaction():
            acts.pop(first)()
            later = pool.submit(contender, ready, *acts.values())
            wait_for_work_lock(ready.get(timeout=5))
            assert not later.done()
        if first == "ignore":
            with pytest.raises(RequestSetAside):
                later.result(timeout=10)
        else:
            later.result(timeout=10)
    request.refresh_from_db()
    assert request.state == ("new" if first == "ignore" else "resolved")
    assert home.stages()[str(request.pk)] == "history"


# --- What each reader sees ----------------------------------------------------


@BOTH
def test_nothing_of_theirs_is_to_enter_by_hand(response_service, live):
    """The count of Home, My review work and Data to fix in ParishSoft is of the
    rows that its link opens, so an accepted request set aside isn't in it."""
    home = Home(response_service, live=live)
    key = home.add(9, 11)
    for ministry in (9, 11):
        home.decide_request(home.request(key, ministry), "accept")

    def waiting():
        """The count, and how many rows Ministry requests lists there."""
        campaign = Campaign.objects.get(pk=home.harness.campaign.pk)
        with web():
            count = admin_context.roster_entry_count(
                home.staff, campaign, "production" if live else "testing"
            )
        return count, list(home.stages().values()).count("to_enter_by_hand")

    assert waiting() == (2, 2)
    home.decide_person(key, "ignore")
    assert waiting() == (0, 0)
    home.decide_person(key, "back_to_review")
    assert waiting() == (2, 2)


@BOTH
def test_the_hub_never_says_the_family_removed_them(response_service, live):
    """The form leaves an ignored New Member out, so the next response does not name
    them. Their tab still does, as a New Member whom Staff ignored."""
    home = Home(response_service, live=live)
    key = home.add(9)
    home.decide_person(key, "ignore")
    for _ in range(2):
        response = home.submit()
        assert key not in response.answers["proposed_members"]
        campaign = home.harness.campaign.pk
        with web():
            census = read_hub_census(
                campaign,
                response.family_id,
                census=True,
                scope=counted_now(campaign),
            )
        (tab,) = [item for item in census.members if item.entity[1] == key]
        assert (tab.label, tab.mark) == ("Person, New", "new")
        assert tab.addition.stage_label == "Ignored"


def test_the_lists_and_counts_leave_them_out(response_service):
    """Staff's and a leader's stages, a leader's Home, contact details, the Family
    hub, and what dropping the Ministry would touch."""
    home = with_leaders(response_service)
    campaign = home.harness.campaign
    pantry = actor(home.harness, {"ministry_leader"}, (9,))
    key = home.add(9)
    request, mine = home.request(key, 9), home.request("3", 9)

    def panel():
        """How many requests a leader's Home says wait for Food pantry."""
        with web():
            return my_ministries(campaign.pk, pantry)["total"]

    def contact():
        """Whether the leader may read the person's email."""
        with web(), transaction.atomic():
            rows = followup_page(
                campaign.pk, FollowupQuery(), pantry, request_id=request.pk
            )["rows"]
            (found,) = request_contacts(campaign.pk, pantry, rows).values()
        return found["email_visibility"]

    def touched():
        """The answers and open requests a removal of Food pantry names."""
        return impact(campaign, [9])[1][9]

    def hub():
        """The New Member's tab: each request's stage and note."""
        family = request.submission.family_id
        with web():
            rows = read_member_ministry(
                campaign.pk, family, ("proposed_member", key), counted_now(campaign.pk)
            )
        return [(str(row.stage_label), row.note) for row in rows]

    def choices(who):
        """The Stage filter's counts."""
        return [label for _, label in stage_choices_of(home.harness, who)]

    assert panel() == 2 and contact() == "available"
    assert touched() == {"answers": 2, "open": 2}
    assert hub() == [("To review", "")]
    home.decide_person(key, "ignore")
    assert panel() == 1 and contact() == "not_published"
    assert touched() == {"answers": 1, "open": 1}
    assert hub() == [("History", ASIDE)]
    # Staff also have Member 3's leave of Choir to review.
    for who, waiting in ((home.staff, 2), (pantry, 1)):
        assert str(request.pk) not in drawn_at(home.harness, who, "all")
        assert str(mine.pk) in drawn_at(home.harness, who, "to_review")
        row = drawn_at(home.harness, who, "history")[str(request.pk)]
        assert row["decision_label"] == ASIDE and not row["kinds"]
        assert choices(who)[0] == f"To review ({waiting})"
        assert any(label == "History (1)" for label in choices(who))
    home.decide_person(key, "back_to_review")
    assert panel() == 2 and contact() == "available" and hub() == [("To review", "")]


def test_the_pages(response_service, google):
    """The leader's list, file and request page, and a bulk Accept posted from a page
    drawn before the Ignore, as ``pk-admin post`` sends it too."""
    home = with_leaders(response_service)
    browser, _, _, _ = leader(home.harness, google)
    key = home.add(9)
    request, mine = home.request(key, 9), home.request("3", 9)
    route = reverse("admin:ministry_report")
    page = reverse("admin:ministry_followup_item", args=[request.pk])
    export = reverse("admin:ministry_followup_export")
    chosen = {"search": "", "ministry": "", "kind": "any", "members": "current"}
    home.decide_person(key, "ignore")
    with web():
        response, body = search(
            browser,
            route,
            chosen
            | {"stage": "to_review", "bulk": "accept", "bulk_key": str(uuid4())}
            | {"bulk_note": "", "item": [f"{mine.pk}:1", f"{request.pk}:1"]},
        )
        assert response.status_code == 200
        assert b"None of the 2 was recorded. " in body
        assert b": this New Member is Ignored. Untick it if it is still" in body
        assert not MinistryWorkflowRevision.objects.filter(request=mine).exists()
        assert f"requests-row-{request.pk}".encode() not in body
        response, body = get(browser, page)
        assert response.status_code == 200
        assert b'id="followup-set-aside"' in body
        for absent in (b"followup-save", b"replaced or withdrawn", b"is decided"):
            assert absent not in body
        for stage, listed in (("all", False), ("history", True)):
            response, body = search(
                browser,
                export,
                chosen | {"stage": stage, "format": "csv", "browser_timezone": "UTC"},
            )
            assert response.status_code == 200
            assert (b"New Member" in body) is listed, stage
            assert (ASIDE.encode() in body) is listed
    assert not MinistryWorkflowRevision.objects.exists()


def test_an_entered_request_of_somebody_the_family_removed(response_service):
    """Staff entered the person and one request; the Family then removes them on a
    form it had open. The entered request stays and says so (#3310)."""
    home = Home(response_service)
    key = home.add(9, 11)
    form = home.open()
    home.decide_request(home.request(key, 9), "accept")
    home.decide_request(home.request(key, 9), "entered_by_hand")
    home.decide_person(key, "enter")
    home.send(form, removed(key))
    assert home.states(key) == [(9, "resolved"), (11, "cancelled")]
    (line,) = home.words(key, "entered_by_hand")
    assert "Family removed this New Member" in line and "unticked" not in line


# --- The migration's own check ------------------------------------------------

REPLACED = (
    "stewardship_ministry_revision_guard_v1",
    "stewardship_ministry_roster_entry_guard_v1",
    "stewardship_ministry_followup_v1",
    "stewardship_ministry_packet_v1",
    "stewardship_ministry_report_v3",
    "stewardship_ministry_followup_v3",
    "stewardship_ministry_packet_v2",
    "stewardship_ministry_report_v5",
)
BROKEN = {name: definition_before("0251", name) for name in REPLACED} | {
    "reading": "DROP FUNCTION public.stewardship_ministry_request_set_aside_v1(uuid)",
    "rights": f"ALTER FUNCTION public.{REPLACED[0]}() SECURITY DEFINER",
    "trigger": "ALTER TABLE public.stewardship_ministry_revision"
    " DISABLE TRIGGER stewardship_ministry_revision_guard",
}


@pytest.mark.parametrize("stale", BROKEN)
@pytest.mark.usefixtures("before_0276")
def test_the_migrations_check_refuses_a_stale_schema(stale):
    """0251's DO block passes on the installed schema, and fails over any earlier
    function, changed rights or a disabled trigger."""
    saved = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(CONTEXT_BEFORE_0272)
        cursor.execute(saved)
        cursor.execute(check)
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(BROKEN[stale])
        with (
            pytest.raises(DatabaseError, match="Migration 0251"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
