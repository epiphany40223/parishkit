"""A refresh checks a New Member's Ministry requests (#3714, migration 0282).

The refresh fails whole when the check's guard refuses one of its checks, so both
must read each request alike. ``CASES`` says what each state of the data means.
Every case runs a real promotion on the worker's own login, whose guard admits
what the refresh wrote, and then offers the guard each other answer inside a
promotion, which it refuses, one refusal to a test. So the two agree on every
case, also where the answer is no check at all.
"""

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import refresh_checks
from parishkit.stewardship.responses.census_resolution import InvalidMemberId
from parishkit.stewardship.responses.models import AddedMemberLink, ProposedChange
from parishkit.stewardship.workflows.models import MinistryRequest, RefreshCheck

from ..census_factory import member
from .census_decisions import decide as census_decide
from .earlier_guards import definition_before
from .response_builders import answers_for, ministry_source, respond, revisit, start
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_census_review_postgresql import fresh
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide, requests
from .test_publication_plans_postgresql import owner
from .test_published_refresh_postgresql import mark
from .test_refresh_checks_postgresql import (  # noqa: F401 (started: fixture)
    checks,
    started,
    view,
)

pytestmark = pytest.mark.django_db(transaction=True)

GUARD = "stewardship_refresh_check_guard_v1"
READ = "stewardship_new_member_ministry_held_v1"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0282_new_member_request_checks.sql"
).read_text(encoding="utf-8")
PANTRY, CHOIR = 9, 4
# The ParishSoft Member DUID of the person added, and of somebody else.
PERSON, OTHER = 7, 8


@dataclass(frozen=True)
class Case:
    """One state of a New Member's request marked Entered by hand.

    ``typed`` is the DUID typed at the mark ("" for none) and ``linked`` whether
    a refresh then linked the person to ``PERSON``. ``retyped`` is a DUID typed
    on the same row afterwards. ``people`` are the new Members in the
    refresh's data, each with what differs; ``roster`` those of them in the
    Ministry, and ``ended`` those whose membership has ended. ``then`` names one
    more step. ``expected`` is the check the refresh writes, or None.
    """

    typed: str = ""
    linked: bool = False
    retyped: str = ""
    people: dict = field(default_factory=lambda: {PERSON: {}})
    roster: tuple = ()
    ended: tuple = ()
    listed: bool = True
    then: str = ""
    expected: str | None = None


TYPED = Case(typed=str(PERSON))
LINKED = Case(linked=True)
BOTH = replace(LINKED, retyped=str(OTHER), people={PERSON: {}, OTHER: {}})
CASES = {
    "typed, in the Ministry": replace(TYPED, roster=(PERSON,), expected="confirmed"),
    "typed, not in the Ministry": replace(TYPED, expected="unchanged"),
    "typed, had the Ministry and lost it": replace(
        TYPED, ended=(PERSON,), expected="unchanged"
    ),
    "typed, somebody else in the Ministry": replace(
        TYPED, people={PERSON: {}, OTHER: {}}, roster=(OTHER,), expected="unchanged"
    ),
    "typed, the Ministry gone": replace(TYPED, listed=False),
    "typed, of another Family": replace(
        TYPED, people={PERSON: {"familyDUID": 2}}, roster=(PERSON,)
    ),
    "typed, inactive": replace(
        TYPED, people={PERSON: {"memberStatus": "Inactive"}}, roster=(PERSON,)
    ),
    "typed, deceased": replace(
        TYPED, people={PERSON: {"memberStatus": "Deceased"}}, roster=(PERSON,)
    ),
    "typed, absent": replace(TYPED, people={OTHER: {}}, roster=(OTHER,)),
    "linked, in the Ministry": replace(LINKED, roster=(PERSON,), expected="confirmed"),
    "linked, not in the Ministry": replace(LINKED, expected="unchanged"),
    "linked, inactive since": replace(
        LINKED, people={PERSON: {"memberStatus": "Inactive"}}, roster=(PERSON,)
    ),
    "both, the typed one in the Ministry": replace(
        BOTH, roster=(OTHER,), expected="confirmed"
    ),
    "both, the linked one in the Ministry": replace(
        BOTH, roster=(PERSON,), expected="unchanged"
    ),
    "neither": Case(people={PERSON: {}, OTHER: {}}, roster=(PERSON, OTHER)),
    "a typed DUID corrected": Case(
        typed=str(OTHER),
        retyped=str(PERSON),
        roster=(PERSON,),
        expected="confirmed",
    ),
    "a DUID given after a mark without one": Case(
        retyped=str(PERSON),
        people={PERSON: {}, OTHER: {}},
        roster=(PERSON,),
        expected="confirmed",
    ),
    "the link is another New Member's typed DUID": replace(
        LINKED, roster=(PERSON,), then="other typed"
    ),
    "the New Member's mark undone": replace(TYPED, roster=(PERSON,), then="undone"),
    "the person taken back by the Family": replace(
        TYPED, roster=(PERSON,), then="taken back"
    ),
    "the person taken back, and Staff entered that": replace(
        TYPED, roster=(PERSON,), then="taken back, entered"
    ),
}
WRONG = [
    pytest.param(name, outcome, id=f"{name}-{outcome}")
    for name, case in CASES.items()
    for outcome in ("confirmed", "unchanged")
    if outcome != case.expected
]


def refresh(harness, *, people=None, roster=(), ended=(), listed=True, choir=True):
    """Promote a full refresh on the worker's own login.

    ``people`` are more Members of Family 1 than Member 3, by DUID with what
    differs; ``roster`` those in Food pantry and ``ended`` those who left it.
    Without ``listed`` ParishSoft no longer has that Ministry; without ``choir``
    Member 3 has left the Choir.
    """
    data = ministry_source()
    for duid, record in (people or {}).items():
        data.members[duid] = {**data.members[3], "memberDUID": duid, **record}
    data.ministry_type_memberships[PANTRY]["membership"] += [
        {
            "memberId": duid,
            "ministryRoleId": 7,
            "ministryRoleName": "Member",
            "startDate": "2026-01-01",
            "endDate": "2026-03-01" if duid in ended else None,
        }
        for duid in (*roster, *ended)
    ]
    if not choir:
        data.ministry_type_memberships[CHOIR]["membership"] = []
    if not listed:
        del data.ministry_types[PANTRY]
        del data.ministry_type_memberships[PANTRY]
    snapshot, claim = prepare(data)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        return promote(snapshot, claim, harness.campaign, harness.rings)


def added(harness, *ministries):
    """The Family adds a New Member who asks to join ``ministries``; their change."""
    form = revisit(harness)
    answers = answers_for(form)
    key = str(uuid4())
    answers["proposed_members"][key] = member(first_name="New", last_name="Person")
    answers["ministries"]["proposed_members"][key] = {"join": list(ministries)}
    respond(harness, form, answers)
    return person(key)


def person(key):
    """The current New Member change of local id ``key``."""
    return ProposedChange.objects.exclude(
        execution__in=["superseded", "cancelled"]
    ).get(entity_kind="proposed_member", entity_key=key, field="new_member")


def asked(change, ministry=PANTRY):
    """The person's standing request to join ``ministry``."""
    return MinistryRequest.objects.exclude(state__in=["superseded", "cancelled"]).get(
        entity_kind="proposed_member",
        entity_key=change.entity_key,
        ministry_duid=ministry,
    )


def tick(harness, staff, request):
    """Staff accept ``request`` and mark it Entered by hand."""
    decide(harness, staff, "accept", request)
    decide(harness, staff, "entered_by_hand", request)
    return request


def arrange(harness, case):
    """Bring a New Member's request to ``case``'s state, and return the request."""
    staff = actor(harness, {"staff"}, ())
    change = added(harness, PANTRY)
    other = added(harness, PANTRY) if case.then == "other typed" else None
    # A form that still shows the person when Staff enter them.
    form = revisit(harness) if case.then.startswith("taken back") else None
    change = mark(harness, staff.identity, person(change.entity_key), case.typed)
    if case.linked:
        refresh(harness, people={PERSON: {}})
        assert AddedMemberLink.objects.get().member_key == str(PERSON)
    if case.retyped:
        change = mark(harness, staff.identity, change, case.retyped)
    if other:
        mark(harness, staff.identity, person(other.entity_key), str(PERSON))
    request = tick(harness, staff, asked(change))
    if case.then == "undone":
        census_decide(
            harness, staff.identity, [change], "back_to_review", note="Not this one"
        )
        assert fresh(change).execution == "pending"
    if form:
        # The Family removes them there: a second change, the entered one stays.
        answers = answers_for(form)
        del answers["proposed_members"][change.entity_key]
        del answers["ministries"]["proposed_members"][change.entity_key]
        respond(harness, form, answers)
        back = ProposedChange.objects.get(
            entity_key=change.entity_key, execution="pending"
        )
        assert back.submitted_value is None
        assert fresh(change).execution == "resolved_external"
        if case.then == "taken back, entered":
            assert mark(harness, staff.identity, back, "").pk == back.pk
    return request


def data(case):
    """The refresh of ``case``, as ``refresh`` takes it."""
    return {
        "people": case.people,
        "roster": case.roster,
        "ended": case.ended,
        "listed": case.listed,
    }


@pytest.mark.usefixtures("started")
@pytest.mark.parametrize("name", CASES)
def test_the_refresh_writes_the_check_of_each_case(response_service, name):
    """The guard admits what the refresh writes, on the worker's own login."""
    case = CASES[name]
    harness = setup(response_service)
    request = arrange(harness, case)
    refresh(harness, **data(case))
    assert checks(request=request) == ([case.expected] if case.expected else [])


@pytest.mark.parametrize(("name", "outcome"), WRONG)
def test_the_guard_refuses_every_other_answer(
    response_service, monkeypatch, name, outcome
):
    """What the refresh does not write for a case, the guard refuses."""
    case = CASES[name]
    harness = setup(response_service)
    request = arrange(harness, case)

    def forged(snapshot, corpus, campaign_id, full):
        """The one check that the case does not bear out."""
        yield RefreshCheck(
            snapshot_id=snapshot.pk,
            full_refresh=full,
            request_id=request.pk,
            item_version=request.version,
            outcome=outcome,
        )

    monkeypatch.setattr(refresh_checks, "_checks", forged)
    with pytest.raises(DatabaseError, match="differs from its roster evidence"):
        refresh(harness, **data(case))
    assert not RefreshCheck.objects.filter(request=request).exists()


def test_the_guard_refuses_a_confirmation_before_the_mark(
    response_service, monkeypatch
):
    """Strict phase order holds for a New Member too: accepted, in the Ministry
    and not marked entered is still To enter by hand."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    change = mark(harness, staff.identity, added(harness, PANTRY), str(PERSON))
    request = asked(change)
    decide(harness, staff, "accept", request)
    shown = {"people": {PERSON: {}}, "roster": (PERSON,)}
    refresh(harness, **shown)
    assert checks(request=request) == []

    def forged(snapshot, corpus, campaign_id, full):
        """Confirmed, without the mark."""
        yield RefreshCheck(
            snapshot_id=snapshot.pk,
            full_refresh=full,
            request_id=request.pk,
            item_version=request.version,
            outcome="confirmed",
        )

    monkeypatch.setattr(refresh_checks, "_checks", forged)
    with pytest.raises(DatabaseError, match="requires a decided request"):
        refresh(harness, **shown)


def test_a_missed_entry_is_not_seen_until_it_is_made(
    response_service,
    started,  # noqa: F811
    monkeypatch,
):
    """Staff see Not seen in ParishSoft after two refreshes, and Confirmed once the
    Ministry is entered, for good: the person may leave the Family later."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    request = arrange(harness, TYPED)

    def row():
        """The request's row, as Staff see it."""
        return view(harness, staff)[str(request.pk)]

    refresh(harness, people={PERSON: {}})
    assert not row()["not_seen"]
    refresh(harness, people={PERSON: {}})
    assert row()["not_seen"] and row()["placement"].stage is Stage.ENTERED_BY_HAND
    refresh(harness, people={PERSON: {}}, roster=(PERSON,))
    assert row()["placement"].stage is Stage.CONFIRMED and not row()["not_seen"]
    # A Confirmed request is not looked up again.
    held, looked_up = refresh_checks._new_members_held, []

    def spy(rows, evidence):
        """The real reading, which notes what it is asked for."""
        looked_up.extend(rows)
        return held(rows, evidence)

    monkeypatch.setattr(refresh_checks, "_new_members_held", spy)
    refresh(harness, people={PERSON: {}})
    refresh(harness)
    assert looked_up == []
    assert checks(request=request) == ["unchanged", "unchanged", "confirmed"]
    assert row()["placement"].stage is Stage.CONFIRMED


def test_the_form_still_shows_a_confirmed_choice_of_a_person_sent_back(
    response_service,
):
    """Staff undo the mark of a Confirmed New Member, so the form has the person
    again. It has none of their Ministries from ParishSoft, so it shows the choice
    of the Confirmed request, and no answer makes a second one. That request can be
    undone too, and the next refresh after a new mark confirms it afresh."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    request = arrange(harness, TYPED)
    shown = {"people": {PERSON: {}}, "roster": (PERSON,)}
    refresh(harness, **shown)

    def row():
        """The request's row, as Staff see it."""
        return view(harness, staff)[str(request.pk)]

    def submit(*join):
        """The Family opens the form, which shows the choice, and sends ``join``."""
        form = revisit(harness)
        key = request.entity_key
        assert form["ministries"]["proposed_members"][key]["join"] == [PANTRY]
        answers = answers_for(form)
        answers["ministries"]["proposed_members"][key]["join"] = list(join)
        respond(harness, form, answers)
        assert MinistryRequest.objects.get(entity_key=key).state == "resolved"
        assert row()["placement"].stage is Stage.CONFIRMED

    change = person(request.entity_key)
    assert checks(proposal=change) == ["confirmed"]
    census_decide(harness, staff.identity, [change], "back_to_review", note="Wrong")
    submit(PANTRY)
    submit()
    submit(PANTRY)
    request.refresh_from_db()
    decide(harness, staff, "back_to_review", request, note="Wrong person")
    assert row()["placement"].stage is Stage.TO_ENTER_BY_HAND
    mark(harness, staff.identity, person(request.entity_key), str(PERSON))
    refresh(harness, **shown)
    # In ParishSoft and not marked: no check, and the row does not say so.
    assert checks(request=request) == ["confirmed"] and not row()["already_held"]
    request.refresh_from_db()
    decide(harness, staff, "entered_by_hand", request)
    refresh(harness, **shown)
    assert checks(request=request) == ["confirmed", "confirmed"]
    assert row()["placement"].stage is Stage.CONFIRMED


@pytest.mark.usefixtures("started")
def test_each_request_of_one_person_has_its_own_check(response_service):
    """One Ministry entered, one missed, in one refresh; and an ignored request
    notes that ParishSoft matches the Family's answer, as a Member's does."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    change = mark(harness, staff.identity, added(harness, PANTRY, CHOIR), str(PERSON))
    pantry, choir = asked(change), asked(change, CHOIR)
    second = mark(harness, staff.identity, added(harness, PANTRY), str(OTHER))
    ignored = asked(second)
    tick(harness, staff, pantry)
    tick(harness, staff, choir)
    decide(harness, staff, "ignore", ignored)
    refresh(harness, people={PERSON: {}, OTHER: {}}, roster=(PERSON, OTHER))
    assert checks(request=pantry) == ["confirmed"]
    assert checks(request=choir) == ["unchanged"]
    assert checks(request=ignored) == ["ignored_now_matches"]


def test_an_edited_request_is_judged_by_the_ministry_it_went_into(response_service):
    """Edited from the Choir into Food pantry, only Food pantry counts."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    change = mark(harness, staff.identity, added(harness, CHOIR), str(PERSON))
    request = asked(change, CHOIR)
    decide(harness, staff, "edit", request, fields={"value": [str(PANTRY)]})
    decide(harness, staff, "entered_by_hand", request)
    refresh(harness, people={PERSON: {}}, roster=(PERSON,))
    assert checks(request=request) == ["confirmed"]


def test_two_new_members_with_one_duid(response_service):
    """The second mark refuses the first one's DUID. Should two rows hold it all
    the same, both are read as that Member and the refresh still succeeds."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    first, second = added(harness, PANTRY), added(harness, PANTRY)
    first = mark(harness, staff.identity, person(first.entity_key), str(PERSON))
    with pytest.raises(InvalidMemberId, match="Another New Member"):
        mark(harness, staff.identity, second, str(PERSON))
    second = mark(harness, staff.identity, fresh(second), str(OTHER))
    owner(
        "UPDATE stewardship_proposal_resolution SET member_duid=%s"
        " WHERE proposal_id=%s",
        [PERSON, second.pk],
    )
    both = [tick(harness, staff, asked(change)) for change in (first, second)]
    refresh(harness, people={PERSON: {}}, roster=(PERSON,))
    assert [checks(request=request) for request in both] == [["confirmed"]] * 2


def test_a_new_member_has_no_request_to_leave(response_service):
    """So no refresh meets one: the table refuses it."""
    harness = setup(response_service)
    request = asked(added(harness, PANTRY))
    with pytest.raises(DatabaseError, match="ministry_request_action"):
        owner(
            "UPDATE stewardship_ministry_request SET action='leave' WHERE id=%s",
            [request.pk],
        )


def test_a_testing_answer_is_checked(response_service):
    """A rehearsal's New Member is found by the typed DUID (links are for live
    answers only)."""
    start(response_service)
    request = arrange(response_service, TYPED)
    refresh(response_service, people={PERSON: {}}, roster=(PERSON,))
    assert checks(request=request) == ["confirmed"]


def earlier(monkeypatch):
    """Make the refresh the earlier release's: it reads no New Member's request."""
    monkeypatch.setattr(
        refresh_checks,
        "_new_members_held",
        lambda rows, evidence: {row.pk: None for row in rows},
    )


def test_an_entry_marked_before_the_upgrade(
    response_service,
    started,  # noqa: F811
    monkeypatch,
):
    """Refreshes of the earlier release, with its guard, pass a New Member's
    request by. The first one after the upgrade confirms an entry that is there,
    and the second calls a missed one Not seen. A Member's Confirmed check stays the
    one row it was."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    _, leave = requests()
    change = mark(harness, staff.identity, added(harness, PANTRY, CHOIR), str(PERSON))
    there = tick(harness, staff, asked(change))
    missed = tick(harness, staff, asked(change, CHOIR))
    tick(harness, staff, leave)
    shown = {"people": {PERSON: {}}, "roster": (PERSON,), "choir": False}
    with connection.cursor() as cursor:
        cursor.execute(definition_before("0282", GUARD))
    try:
        with monkeypatch.context() as before:
            earlier(before)
            refresh(harness, **shown)
            refresh(harness, **shown)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", GUARD))
    assert checks(request=there) == checks(request=missed) == []
    kept = RefreshCheck.objects.get(request=leave)
    assert kept.outcome == "confirmed"
    refresh(harness, **shown)
    rows = view(harness, staff)
    assert rows[str(there.pk)]["placement"].stage is Stage.CONFIRMED
    assert not rows[str(missed.pk)]["not_seen"]
    refresh(harness, **shown)
    assert view(harness, staff)[str(missed.pk)]["not_seen"]
    assert RefreshCheck.objects.get(request=leave).created_at == kept.created_at


@pytest.mark.usefixtures("started")
def test_the_new_guard_admits_a_refresh_of_the_earlier_release(
    response_service, monkeypatch
):
    """A worker still on the earlier release checks Members only, and succeeds."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    _, leave = requests()
    request = arrange(harness, TYPED)
    tick(harness, staff, leave)
    earlier(monkeypatch)
    refresh(harness, people={PERSON: {}}, roster=(PERSON,))
    assert checks(request=request) == []
    assert checks(request=leave) == ["unchanged"]


# ------------------------------------------------------------- the frozen file


def parts():
    """0282's record of the guard's rights, and its closing check."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    return record, FROZEN[FROZEN.index("DO $check$") :]


def test_the_file_installs_over_the_earlier_guard_and_keeps_its_rights():
    """Run whole on a database that has the state before it."""
    rights = (
        "SELECT p.proowner, p.proacl::text, p.proconfig, p.prosecdef, p.provolatile"
        " FROM pg_proc p WHERE p.proname=%s"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(definition_before("0282", GUARD))
        cursor.execute(f"DROP FUNCTION public.{READ}(uuid,uuid)")
        cursor.execute(rights, [GUARD])
        before = cursor.fetchall()
        cursor.execute(FROZEN)
        cursor.execute(rights, [GUARD])
        assert cursor.fetchall() == before and len(before) == 1
        transaction.set_rollback(True)


STALE = {
    "the earlier guard": (definition_before("0282", GUARD), "guard is not installed"),
    "a guard with other rights": (
        f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER",
        "lost or changed its owner",
    ),
    "a trigger turned off": (
        "ALTER TABLE public.stewardship_refresh_check"
        " DISABLE TRIGGER stewardship_refresh_check_guard",
        "guard is not installed",
    ),
    "no reading": (
        f"DROP FUNCTION public.{READ}(uuid,uuid)",
        "reading of a New Member's Ministry",
    ),
    "a reading with other rights": (
        f"ALTER FUNCTION public.{READ}(uuid,uuid) SECURITY DEFINER",
        "reading of a New Member's Ministry",
    ),
    "a reading that ignores the link": (
        definition_before("0283", READ).replace(
            "coalesce(person.typed,link.member_key)", "person.typed"
        ),
        "reading of a New Member's Ministry",
    ),
}


@pytest.mark.parametrize("stale", STALE)
def test_the_closing_check_refuses_a_stale_install(stale):
    """It passes on what the file installs and refuses each other state. A later
    file (0301, #4361) replaces the guard, so 0282's own is put back first."""
    record, check = parts()
    statement, message = STALE[stale]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(definition_before("0283", GUARD))
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0282: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
