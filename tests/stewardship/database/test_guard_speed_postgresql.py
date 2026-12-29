"""Decisions on Ministry requests and the Family directory read less (#4243, 0298).

Migration 0298 replaces two functions that must answer as they did: the guard of
a decision, compared here with the one before it over every kind of actor, state
of a request and decision, forged ones included; and the directory's selection,
compared over every order and filter. What each reads is counted, never timed.
The last tests are the migration's own.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.reports.directories import RESPONSES
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryWorkflowRevision,
)

from .auth_builders import unguarded
from .campaign_builders import campaign_clock, complete_empty_catchup
from .earlier_guards import definition_before
from .family_name_cases import member, seed_name_cases
from .leader_builders import promote_leaders
from .plan_work import analyze_all, nested_plans
from .response_builders import activate_response_service, configure
from .role_grants import schema_owner, web_login
from .test_family_search_postgresql import add_family, examples, load
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_ministry_reports_postgresql import actor
from .test_ministry_submit_postgresql import Home, joins, source
from .test_policy_postgresql import user
from .test_response_metrics_postgresql import (
    EVERYONE,
    dispatch_all,
    funnel,  # noqa: F401
    live_login,
    open_form,
    prepare_all,
    progress_to,
    respond,
)

pytestmark = pytest.mark.django_db(transaction=True)

GUARD = "stewardship_ministry_revision_guard_v1"
REPORT = "stewardship_directory_report_v2"
FROZEN = (SCHEMA_FILES / "migrations/0298_guard_speed.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
# As 0298 found them, and as it left them, whatever a later file does.
BEFORE = {name: definition_before("0298", name) for name in (GUARD, REPORT)}
AFTER = {name: definition_before("0298~", name) for name in (GUARD, REPORT)}

# --- The guard of a decision ----------------------------------------------------

NO_AUTHORITY = "Ministry follow-up change lacks current authority/version"
NOT_VALID = "Ministry follow-up change is not valid for this request"
SOMEBODY = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
REVISION = UUID("1a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
# Member 3 asks to join Food pantry (9) and Ushers (11). Greeters (12) is offered
# too, 99 is not.
PANTRY, USHERS, GREETERS, CHOIR = 9, 11, 12, 4
LEADERS = {
    "leader-9@example.org": [PANTRY],
    "leader-4@example.org": [CHOIR],
    "leader-9-12@example.org": [PANTRY, GREETERS],
}

ACCEPTED = "state='resolved',outcome='joined',resolved_at=now()"
# Each state a request can be in, as what is set on the row and what is added.
STATES = {
    "to review": (),
    "assigned": (f"state='assigned',assignee_id='{SOMEBODY}'",),
    "in progress": ("state='in_progress'",),
    "accepted": (ACCEPTED,),
    "accepted, edited to Greeters": (f"{ACCEPTED},reviewed_ministry_duid=12",),
    "accepted, by the parish": (f"{ACCEPTED},parish_added=true",),
    "accepted, by a refresh": (
        f"{ACCEPTED},resolution_source_id="
        "(SELECT snapshot_id FROM stewardship_source_current)",
    ),
    "entered": (
        ACCEPTED,
        "INSERT INTO stewardship_ministry_roster_entry (id,correlation_id,actor_id,"
        "request_id,sequence,entered,request_key) VALUES (gen_random_uuid(),"
        "gen_random_uuid(),gen_random_uuid(),%s,1,true,gen_random_uuid())",
    ),
    "confirmed": (
        ACCEPTED,
        "INSERT INTO stewardship_refresh_check (id,correlation_id,snapshot_id,"
        "full_refresh,request_id,item_version,outcome) SELECT gen_random_uuid(),"
        "gen_random_uuid(),gen_random_uuid(),true,id,version,'confirmed' "
        "FROM stewardship_ministry_request WHERE id=%s",
    ),
    "declined": ("state='resolved',outcome='declined',resolved_at=now()",),
    "closed": ("state='closed_no_response',outcome='no_response',resolved_at=now()",),
    "cancelled": ("state='cancelled'",),
    "superseded": (
        "state='superseded',superseded_by_id=(SELECT id FROM "
        "stewardship_ministry_request WHERE ministry_duid=11 LIMIT 1)",
    ),
}
OPEN = ("to review", "assigned", "in progress")

JOINED = {"state": "resolved", "outcome": "joined"}
CALLED = datetime(2026, 1, 2, tzinfo=UTC)
# Each decision, as the revision's columns.
DECISIONS = {
    "in progress": {"state": "in_progress"},
    "accept": JOINED,
    "decline": {"state": "resolved", "outcome": "declined"},
    "close": {"state": "closed_no_response", "outcome": "no_response"},
    "edit to Greeters": JOINED | {"reviewed_ministry_duid": GREETERS},
    "edit to Choir": JOINED | {"reviewed_ministry_duid": CHOIR},
    "back, with a note": {"state": "in_progress", "decision_note": "Again"},
    "undo": JOINED | {"decision_note": "Typo"},
    "undo of the edit": JOINED
    | {"reviewed_ministry_duid": GREETERS, "decision_note": "Typo"},
    "undo without a note": JOINED | {"decision_note": " "},
}
# One fault each, over a decision that is accepted without it: the actor, the
# state, the decision, the fault and the refusal.
FORGED = {
    "older version": ("staff", "to review", JOINED, {"expected_version": 9}, 0),
    "too long a note": ("staff", "to review", JOINED, {"notes": "x" * 5001}, 0),
    "too long a contact note": (
        "staff",
        "to review",
        JOINED | {"contact_channel": "phone", "contact_at": CALLED},
        {"contact_notes": "x" * 2001},
        0,
    ),
    "too long a reason": (
        "staff",
        "to review",
        JOINED,
        {"decision_note": "x" * 2001},
        0,
    ),
    "nobody's name": ("staff", "to review", JOINED, {"actor_id": None}, 0),
    "an unknown actor": ("staff", "to review", JOINED, {"actor_id": SOMEBODY}, 0),
    "an unknown request": ("staff", "to review", JOINED, {"request_id": SOMEBODY}, 0),
    "a leave for a join": (
        "staff",
        "to review",
        JOINED,
        {"outcome": "leave_confirmed"},
        1,
    ),
    "an unknown assignee": (
        "staff",
        "to review",
        {"state": "in_progress"},
        {"assignee_id": SOMEBODY},
        1,
    ),
    "a later contact": (
        "staff",
        "to review",
        JOINED | {"contact_channel": "phone", "contact_at": CALLED},
        {"contact_at": datetime.now(UTC) + timedelta(days=2)},
        1,
    ),
    "withdrawn": (
        "staff",
        "to review",
        {"state": "in_progress"},
        {"state": "cancelled"},
        1,
    ),
    "an edit to its own Ministry": (
        "staff",
        "to review",
        JOINED,
        {"reviewed_ministry_duid": PANTRY},
        1,
    ),
    "an edit to a Ministry that is not offered": (
        "staff",
        "to review",
        JOINED,
        {"reviewed_ministry_duid": 99},
        1,
    ),
    "an edit to the Member's other request": (
        "staff",
        "to review",
        JOINED,
        {"reviewed_ministry_duid": USHERS},
        1,
    ),
    "a leader's edit to a Ministry of others": (
        "leads Food pantry",
        "to review",
        JOINED,
        {"reviewed_ministry_duid": GREETERS},
        1,
    ),
    "back, past the mark": (
        "staff",
        "accepted",
        {"state": "in_progress"},
        {"state": "new"},
        1,
    ),
    "back, with a contact": (
        "staff",
        "accepted",
        {"state": "in_progress"},
        {"contact_channel": "phone", "contact_at": CALLED},
        1,
    ),
    "an undo without a note": (
        "staff",
        "entered",
        DECISIONS["undo"],
        {"decision_note": ""},
        1,
    ),
    "a leader's undo": (
        "staff",
        "entered",
        DECISIONS["undo"],
        {"actor_id": "leads Food pantry"},
        1,
    ),
    "an undo to another outcome": (
        "staff",
        "confirmed",
        DECISIONS["undo"],
        {"outcome": "declined"},
        1,
    ),
    "a leader's reopening of a refresh's work": (
        "staff",
        "accepted, by a refresh",
        DECISIONS["back, with a note"],
        {"actor_id": "leads Food pantry"},
        1,
    ),
}


def said(act):
    """The refusal of ``act``, as its code and message, or what it returns; undone."""
    try:
        with transaction.atomic():
            result = act()
            transaction.set_rollback(True)
            return result
    except DatabaseError as error:
        return error.__cause__.sqlstate, error.__cause__.diag.message_primary


def installed_guard(statement):
    """Put a guard in place, for the rest of the caller's transaction."""
    with schema_owner(), connection.cursor() as cursor:
        cursor.execute(statement)


class Desk:
    """A live campaign with two requests of Member 3, and everyone who may try."""

    def __init__(self, harness):
        promote_leaders(harness, source(), LEADERS)
        configure(harness, selected=(CHOIR, PANTRY, USHERS, GREETERS))
        home = object.__new__(Home)
        home.harness = activate_response_service(harness)
        home.submit(joins("3", PANTRY, USHERS))
        self.request = MinistryRequest.objects.get(ministry_duid=PANTRY)

        def signed(roles, scope=()):
            """The portal user with exactly these roles and Ministries."""
            return actor(home.harness, roles, scope).identity

        self.people = {
            "administrator": signed({"administrator"}),
            "staff": signed({"staff"}),
            "leads Food pantry": signed({"ministry_leader"}, (PANTRY,)),
            "leads Choir": signed({"ministry_leader"}, (CHOIR,)),
            "leads both": signed({"ministry_leader"}, (PANTRY, GREETERS)),
            "leads nothing": signed({"ministry_leader"}, (USHERS,)),
            "has no role": user("nobody@example.org").pk,
        }

    def put(self, state):
        """Bring the request into ``state``, as only the owner could."""
        with schema_owner(), unguarded(), connection.cursor() as cursor:
            if not state:
                return
            changes, *more = state
            cursor.execute(
                f"UPDATE stewardship_ministry_request SET {changes} WHERE id=%s",
                [self.request.pk],
            )
            for statement in more:
                cursor.execute(statement, [self.request.pk])

    def decide(self, who, decision):
        """An act that records ``decision``, and returns the row as stored."""
        values = {
            "id": REVISION,
            "correlation_id": REVISION,
            "request_key": REVISION,
            "request_id": self.request.pk,
            "expected_version": self.request.version,
            "actor_id": self.people[who],
        } | decision
        values["actor_id"] = self.people.get(values["actor_id"], values["actor_id"])

        def act():
            """Straight to the guard, past every check of the program."""
            MinistryWorkflowRevision(**values).save(force_insert=True)
            row = MinistryWorkflowRevision.objects.values().get(pk=REVISION)
            assert row.pop("created_at") is not None
            return row

        return act


TAKEN = {
    "": None,
    ", disabled": "UPDATE stewardship_portal_user SET disabled=true WHERE id=%s",
    ", without a rule": "DELETE FROM stewardship_address_rule WHERE email="
    "(SELECT lower(email) FROM stewardship_portal_user WHERE id=%s)",
}


def test_the_guard_decides_as_before(response_service):
    """Every actor, as they are, disabled and without their rule, on a request in
    every state, with every decision: the same row stored, or the same refusal."""
    desk = Desk(response_service)
    seen = []
    with web_login(), transaction.atomic():
        for guard in (BEFORE[GUARD], AFTER[GUARD]):
            installed_guard(guard)
            answers = {}
            for who in desk.people:
                for how, statement in TAKEN.items():
                    # Losing the role is the same for everyone who had one.
                    if statement and who not in ("staff", "leads Food pantry"):
                        continue
                    with transaction.atomic():
                        if statement:
                            with (
                                schema_owner(),
                                unguarded(),
                                connection.cursor() as cursor,
                            ):
                                cursor.execute(statement, [desk.people[who]])
                                assert cursor.rowcount > 0
                        for state, changes in STATES.items():
                            with transaction.atomic():
                                desk.put(changes)
                                for name, decision in DECISIONS.items():
                                    answers[who + how, state, name] = said(
                                        desk.decide(who, decision)
                                    )
                                transaction.set_rollback(True)
                        transaction.set_rollback(True)
            seen.append(answers)
        transaction.set_rollback(True)
    before, now = seen
    assert {key: now[key] for key in now if now[key] != before[key]} == {}
    assert len(now) == 11 * len(STATES) * len(DECISIONS)

    # What the comparison rests on: each actor's own authority is felt.
    def accepted(state, name):
        """Who may take this decision."""
        return {
            who
            for (who, where, what), result in now.items()
            if (where, what) == (state, name) and isinstance(result, dict)
        }

    office = {"administrator", "staff"}
    pantry = office | {"leads Food pantry", "leads both"}
    for state in OPEN:
        assert accepted(state, "accept") == pantry, state
        assert accepted(state, "edit to Greeters") == office | {"leads both"}, state
        assert accepted(state, "edit to Choir") == office, state
    assert accepted("accepted", "back, with a note") == pantry
    edited = "accepted, edited to Greeters"
    assert accepted(edited, "back, with a note") == office | {"leads both"}
    for state in ("entered", "confirmed"):
        assert accepted(state, "undo") == office, state
        assert accepted(state, "undo without a note") == set(), state
    assert accepted("accepted, by a refresh", "back, with a note") == office
    for state in ("cancelled", "superseded"):
        assert not any(accepted(state, name) for name in DECISIONS), state


def test_each_forged_decision_is_refused_as_before(response_service):
    """Each case is accepted without its one fault, and with it refused by both
    guards with the same code and words."""
    desk = Desk(response_service)
    wrong = {}
    with web_login(), transaction.atomic():
        for guard in (BEFORE[GUARD], AFTER[GUARD]):
            installed_guard(guard)
            for name, (who, state, decision, fault, message) in FORGED.items():
                with transaction.atomic():
                    desk.put(STATES[state])
                    sound = said(desk.decide(who, decision))
                    refused = said(desk.decide(who, decision | fault))
                    transaction.set_rollback(True)
                if not isinstance(sound, dict) or refused != (
                    "23514",
                    (NO_AUTHORITY, NOT_VALID)[message],
                ):
                    wrong[name, guard is AFTER[GUARD]] = (sound, refused)
        transaction.set_rollback(True)
    assert not wrong


def owner_connection():
    """Another session, of the schema's owner, whose changes are kept at once."""
    settings = connection.settings_dict
    return psycopg.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        dbname=settings["NAME"],
        autocommit=True,
    )


@pytest.mark.parametrize(
    ("who", "statement"),
    [
        ("staff", TAKEN[", disabled"]),
        ("staff", TAKEN[", without a rule"]),
        ("leads Food pantry", TAKEN[", disabled"]),
        ("leads Food pantry", TAKEN[", without a rule"]),
        # Their role in ParishSoft ends: they lead nothing any more.
        (
            "leads Food pantry",
            "DELETE FROM stewardship_snapshot_roster m "
            "USING stewardship_source_roster p "
            "WHERE p.id=m.payload_id AND p.member_key::int>=900 AND %s::text<>''",
        ),
    ],
    ids=["staff-off", "staff-rule", "leader-off", "leader-rule", "leader-roster"],
)
def test_a_role_taken_between_two_decisions_counts(response_service, who, statement):
    """In one transaction, the second row is refused: nothing the guard read for the
    first is used for it."""
    desk = Desk(response_service)
    accept = desk.decide(who, JOINED)
    answers = []
    with web_login(), transaction.atomic(), owner_connection() as other:
        for taken in (False, True):
            if taken:
                other.execute("SET session_replication_role = replica")
                assert other.execute(statement, [str(desk.people[who])]).rowcount > 0
            for guard in (BEFORE[GUARD], AFTER[GUARD]):
                installed_guard(guard)
                answers.append(said(accept))
        transaction.set_rollback(True)
    first, same, *refused = answers
    assert first == same and first["state"] == "resolved"
    assert refused == [("23514", NO_AUTHORITY)] * 2


def test_the_guard_asks_who_leads_at_most_once(response_service):
    """How often one decision reads the leaders, the dear part, from the whole
    roster: before, once or, for a leader, twice in each of two or three checks;
    now once, and never for Staff."""
    desk = Desk(response_service)
    function = "stewardship_ministry_leaders_v1"

    def reads():
        """The calls in this transaction so far."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT coalesce(sum(calls),0)::int FROM pg_stat_xact_user_functions"
                " WHERE funcname=%s",
                [function],
            )
            return cursor.fetchone()[0]

    counted = {}
    with web_login(), transaction.atomic():
        with schema_owner(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL track_functions='all'")
        for guard in (BEFORE[GUARD], AFTER[GUARD]):
            installed_guard(guard)
            for who in ("staff", "leads both"):
                for name in ("accept", "edit to Greeters"):
                    start = reads()
                    assert isinstance(said(desk.decide(who, DECISIONS[name])), dict)
                    counted.setdefault((who, name), []).append(reads() - start)
        transaction.set_rollback(True)
    assert counted == {
        ("staff", "accept"): [2, 0],
        ("staff", "edit to Greeters"): [3, 0],
        ("leads both", "accept"): [3, 1],
        ("leads both", "edit to Greeters"): [5, 1],
    }


# --- The directory ----------------------------------------------------------------

COLUMNS = (
    "name",
    "duid",
    "invited",
    "link",
    "opened",
    "progressed",
    "submitted",
    "last",
    "submissions",
    "envelope",
    "deliverable",
    "responded",
)
SORTS = [f"{name}{way}" for name in COLUMNS for way in ("", "_desc")]
ANY = {"search": "", "reason": "any", "phone": "any", "response": "any", "sort": "duid"}
FILTERS = [
    *({"sort": sort} for sort in ("likely", *SORTS)),
    *(
        {"reason": reason}
        for reason in ("no_head", "no_address", "invalid_address", "deliverable")
    ),
    *({"phone": phone} for phone in ("yes", "no")),
    *({"reach": reach} for reach in ("email", "mail", "neither")),
    *({"check": one} for one in ("anything", "mailing-name", "envelope")),
    *(
        {"search": text}
        for text in ("o'brien mary", "Given0", "9007", "502-555-0123", "main st")
    ),
]


def parish(families):
    """The examples, ``families`` more with two heads and a child each, and the
    households with something missing."""
    data = examples()
    for index in range(families):
        add_family(
            data,
            20000 + index,
            f"Sample{index % 40}",
            [
                {"firstName": f"Given{index}", "emailAddress": f"m{index}@example.org"},
                {"firstName": "Second", "homePhone": "502-555-0142"},
                {"firstName": "Child", "memberType": "Son"},
            ],
            address=(f"{index} Main St", "Town", "KY", "40000"),
        )
    nameless = {"firstName": "", "lastName": "", "emailAddress": "not-an-address"}
    add_family(data, 9500, "Quiet", [nameless], envelopeNumber=0)
    add_family(data, 9501, "Empty", [])
    gone = {"firstName": "Al", "memberStatus": "Inactive"}
    add_family(data, 9502, "Gone", [gone, {"firstName": "Kid", "memberType": "Son"}])
    add_family(data, 9503, "", [{"firstName": "\tAnn ", "lastName": "Other"}, "Bo"])
    return data


def answer(cursor, function, campaign, filters=None, page=None, **more):
    """The document of ``function``, without the moment it counted at."""
    parameters = {
        "filters": ANY | (filters or {}),
        "postal": False,
        "exact": False,
        "family_id": None,
    } | more
    cursor.execute(
        f"SELECT {function}(%s,%s::jsonb,%s)::text",
        [campaign, json.dumps(parameters), page],
    )
    document = json.loads(cursor.fetchone()[0])
    document["metadata"].pop("counted_at", None)
    return document


def compared(campaign, cases):
    """The cases (filters, page, more) that the earlier selection answers otherwise,
    and how many Families each lists."""
    before, wrong, listed = f"{REPORT}_before", [], []
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(BEFORE[REPORT].replace(REPORT, before))
        cursor.execute(AFTER[REPORT])
        for filters, page, more in cases:
            old, new = (
                answer(cursor, name, campaign, filters, page, **more)
                for name in (before, REPORT)
            )
            if old != new:
                wrong.append((filters, page, more))
            listed.append(len(new["rows"]))
        transaction.set_rollback(True)
    return wrong, listed


def test_the_directory_answers_as_before(response_service):
    """Every Family with every word of its row, in every order and through each kind
    of filter, whole and by page: the same document, which lists somebody."""
    harness = response_service
    load(harness, parish(60))
    campaign = harness.campaign.pk
    # The loader lists no head who is inactive or has no Member row.
    heads = {7_100_001: member("Ann", "Lee"), 7_100_003: None}
    heads[7_100_002] = member("Bob", "Lee", active=False)
    family = {"lastName": "Lee", "portal_eligible": True}
    seed_name_cases(
        SourceCurrent.objects.get().snapshot_id,
        [("odd heads", family, heads, "Lee, Ann")],
        first=9600,
    )
    with connection.cursor() as cursor:
        everyone = answer(cursor, REPORT, campaign)["rows"]
    known = next(row["family_id"] for row in everyone if row["family_id"])
    cases = [(one, None, {}) for one in FILTERS]
    cases += [({}, page, {}) for page in (1, 2)]
    cases += [({}, None, {"responses": True}), ({}, None, {"postal": True})]
    cases.append(({}, None, {"exact": True, "family_id": known}))
    wrong, listed = compared(campaign, cases)
    assert not wrong
    assert [case for case, rows in zip(cases, listed, strict=True) if not rows] == []
    shown = {row["family_duid"]: row for row in everyone}
    # The Family without a Member is not in the campaign.
    assert len(shown) == 72 and 9501 not in shown
    assert sum(len(row["heads"]) for row in everyone) > 130
    assert shown[9503]["heads"][0]["name"] == "Ann Other"
    assert shown[9502]["heads"] == [] and shown[9502]["reason"] == "no_head"
    assert [head["name"] for head in shown[9600]["heads"]] == ["Ann Lee"]


def test_the_response_filters_answer_as_before(funnel):  # noqa: F811
    """Each Response choice, and the orders by a response column, while a campaign's
    Families are invited, open their forms and submit: the same document. Each choice
    lists somebody at one of the moments."""
    harness, _ = funnel
    campaign = harness.campaign.pk
    choices = [*RESPONSES, "yes", "no"]
    cases = [({"response": one}, None, {"responses": True}) for one in choices]
    cases += [({"sort": sort}, None, {"responses": True}) for sort in SORTS]
    most = dict.fromkeys(choices, 0)

    def compare():
        """The same now; what each choice lists counts."""
        wrong, listed = compared(campaign, cases)
        assert not wrong
        for choice, rows in zip(choices, listed, strict=False):
            most[choice] = max(most[choice], rows)

    families = {
        duid: pk
        for duid, pk in FamilyCampaign.objects.values_list("family_duid", "pk")
        if duid in EVERYONE
    }
    due = ScheduleDefinition.objects.get(kind="initial").current_revision.due_at
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(due):
        messages = prepare_all(harness, "production")
    compare()
    dispatch_all(harness, messages, families, due)
    open_form(harness)
    live_login(harness, 12)
    compare()
    progress_to(harness, "ministry")
    for _ in range(2):
        respond(live_login(harness, 11))
    compare()
    assert [choice for choice, rows in most.items() if not rows] == []


# The most Members' rows the selection may read for one Family of two heads: each
# head twice, and the page's telephone numbers. When every head read every Member,
# it was thousands, and grew with the parish.
PER_FAMILY = 40
MEMBERS = ("stewardship_snapshot_member", "stewardship_source_member")


def members_read(node):
    """The rows an executed plan read from the Members' two tables."""
    own = 0
    if node.get("Relation Name") in MEMBERS:
        removed = node.get("Rows Removed by Filter", 0)
        own = (node["Actual Rows"] + removed) * node["Actual Loops"]
    return own + sum(members_read(child) for child in node.get("Plans", []))


def test_the_directory_looks_each_head_up(response_service):
    """The Members' rows read for a Family, with each of the two ways a session may
    plan it, and with the planner's statistics old and new."""
    harness, families = response_service, 300
    load(harness, parish(families))
    parameters = json.dumps(
        {"filters": ANY, "postal": False, "exact": False, "family_id": None}
    )
    read = {}
    for statistics in ("old", "new"):
        if statistics == "new":
            analyze_all()
        for plan in ("force_custom_plan", "force_generic_plan"):
            plans = nested_plans(
                f"SELECT {REPORT}(%s,%s::jsonb,NULL)",
                [harness.campaign.pk, parameters],
                {"auto_explain.log_min_duration": "1", "plan_cache_mode": plan},
            )
            read[statistics, plan] = sum(map(members_read, plans)) / families
    assert all(0 < rows <= PER_FAMILY for rows in read.values()), read


# --- The migration ----------------------------------------------------------------

SIGNATURES = {
    GUARD: f"public.{GUARD}()",
    REPORT: f"public.{REPORT}(uuid,jsonb,integer)",
}
WRITTEN, KEPT = "a function is not installed as written", "a replaced function lost"
REFUSED = {
    "earlier guard": (BEFORE[GUARD], WRITTEN),
    "earlier directory": (BEFORE[REPORT], WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURES[GUARD]} SECURITY DEFINER", WRITTEN),
    "search path": (
        f"ALTER FUNCTION {SIGNATURES[GUARD]} SET search_path TO public",
        WRITTEN,
    ),
    "volatile": (f"ALTER FUNCTION {SIGNATURES[REPORT]} VOLATILE", WRITTEN),
    "jit": (f"ALTER FUNCTION {SIGNATURES[REPORT]} RESET jit", WRITTEN),
    "grant": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURES[REPORT]} FROM PUBLIC", KEPT),
    "trigger": (
        "ALTER TABLE public.stewardship_ministry_revision"
        " DISABLE TRIGGER stewardship_ministry_revision_guard",
        "the follow-up guard is not the trigger it was",
    ),
}


def installed(cursor):
    """Both functions as installed: their whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=ANY(%s) ORDER BY proname",
        [list(BEFORE)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_the_file_says():
    """On the earlier bodies, the whole file installs its own."""
    with transaction.atomic(), connection.cursor() as cursor:
        for statement in AFTER.values():
            cursor.execute(statement)
        expected = installed(cursor)
        for statement in BEFORE.values():
            cursor.execute(statement)
        earlier = installed(cursor)
        assert all(old != new for old, new in zip(earlier, expected, strict=True))
        cursor.execute(FROZEN)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes on what the file installs, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        for definition in AFTER.values():
            cursor.execute(definition)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0298: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
