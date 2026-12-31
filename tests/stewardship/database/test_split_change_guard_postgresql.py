"""The guard of what a response makes, in parts, acts as it did whole (#3904, 0308).

A Family's answers make proposed changes, a request for information and a receipt.
Here every statement that stores, updates or deletes one of them is judged twice
before it runs, each time in a savepoint that is undone: under the guard as 0252
left it, and under the functions 0308 installs. Both must leave the same rows or
refuse with the same code and message (``both``). The first tests take the real
steps, on the real logins: every kind of change that is accepted. The next ones
forge a statement for each refusal of the old guard. The last run the file over the
old guard and its closing check on wrong states.

The functions judged are the ones 0308 made, so a later change to a part breaks
nothing here.
"""

import json
import re
from contextlib import contextmanager, nullcontext
from typing import NamedTuple

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses import reconciliation
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.responses.publication import plan_entity

from .census_decisions import decide, mark
from .earlier_guards import (
    DERIVED,
    DERIVED_BEFORE_0308,
    DERIVED_PARTS,
    definition_before,
)
from .household_reports import (
    ADDED,
    DATE,
    DECEASED,
    MEMBER,
    MOVED,
    NEW,
    Household,
    add_person,
    died,
    here,
    moved,
    remove_person,
)
from .response_builders import (
    activate_response_service,
    follow_up,
    ministry_source,
)
from .role_grants import schema_owner
from .source_builders import prepare, promote
from .task_logins import task_login, web_login
from .test_census_additions_postgresql import add, campaign_of, member_form
from .test_census_pipeline_review_postgresql import prepared
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_publication_plans_postgresql import (
    confirm,
    plan,
    ready,  # noqa: F401 (fixture)
)
from .test_publication_upstream_postgresql import matching
from .test_publication_worker_postgresql import (
    ATTEMPTS,
    confirmed,  # noqa: F401 (fixture)
    contact,
    drained,
    run,
)
from .test_reviewed_form_additions_postgresql import (
    changes,
    parishsoft_nickname,
    set_nickname,
)
from .test_reviewed_form_postgresql import again, drawn_before_the_release

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (SCHEMA_FILES / "migrations/0308_split_change_guard.sql").read_text("utf-8")
CHECK_BLOCK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0308_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
SPLIT = "\n".join(
    definition_before("0308~", name) for name in (DERIVED, *DERIVED_PARTS)
)

CHANGES, REQUESTS, RECEIPTS = TABLES = (
    "stewardship_proposed_change",
    "stewardship_additional_information",
    "stewardship_submission_receipt",
)
# A batch of go-live's cleanup deletes the rows in the trigger of its checkpoint.
JUDGED = "|".join((*TABLES, "stewardship_production_checkpoint"))
STATEMENT = re.compile(rf'\s*(?:INSERT INTO|UPDATE|DELETE FROM) "({JUDGED})"')
DIFFER = "The two guards differ"

# --- Both guards on every statement ----------------------------------------------


def rows(since):
    """Every row of the three tables, by table and id, without its two times but
    with whether it was stamped after ``since``."""
    found = {}
    with schema_owner(), connection.cursor() as cursor:
        for table in TABLES:
            cursor.execute(
                f"SELECT id::text, (to_jsonb(t)-ARRAY['created_at','updated_at']"
                " || jsonb_build_object('stamped',"
                "(to_jsonb(t)->>'updated_at')::timestamptz>=%s::timestamptz))::text"
                f" FROM public.{table} t",
                [since],
            )
            found |= {(table, key): json.loads(row) for key, row in cursor.fetchall()}
    return found


def state(table, row):
    """One row's state in words; a dash when there is none."""
    if row is None:
        return "-"
    if table == CHANGES:
        return f"{row['decision']} {row['execution']}"
    if table == REQUESTS:
        done = "done" if row["followed_up_at"] else "follow up"
        return row["disposition"] + (f", {done}" if row["follow_up_needed"] else "")
    return row["disposition"]


class Judge:
    """Judges each statement under both guards, then lets it run as ever.

    ``steps`` has what the accepted ones did, as (login, table, before, after);
    ``now`` is the guard compared with the old one.
    """

    def __init__(self):
        """Nothing judged yet."""
        self.steps, self.now, self.busy = set(), SPLIT, False

    def __call__(self, execute, sql, params, many, context):
        """Django's execute wrapper: compare, then refuse or run the statement."""
        if self.busy or not isinstance(sql, str) or not STATEMENT.match(sql):
            return execute(sql, params, many, context)
        self.busy = True
        try:
            refusal = self.compare(lambda: execute(sql, params, many, context))
        finally:
            self.busy = False
        if refusal is not None:
            raise refusal
        return execute(sql, params, many, context)

    def compare(self, act):
        """The refusal of ``act``, or None; the same under both guards."""
        answers = []
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, clock_timestamp()::text")
                login, since = cursor.fetchone()
            before = rows(since)
            for functions in (DERIVED_BEFORE_0308, self.now):
                with schema_owner(), connection.cursor() as cursor:
                    cursor.execute(functions)
                answers.append(self.said(act, since))
            transaction.set_rollback(True)
        (refusal, old), (_, new) = answers
        assert new == old, DIFFER
        if refusal is None:
            service = login.removeprefix("pk_stewardship_")
            for table, key in before.keys() | old.keys():
                was, now = before.get((table, key)), old.get((table, key))
                if was != now:
                    self.steps.add(
                        (service, table, state(table, was), state(table, now))
                    )
        return refusal

    @staticmethod
    def said(act, since):
        """What ``act`` comes to, undone: its error with the code and message, or
        None with the rows it leaves."""
        try:
            with transaction.atomic():
                act()
                result = rows(since)
                transaction.set_rollback(True)
                return None, result
        except DatabaseError as error:
            cause = error.__cause__
            return error, (cause.sqlstate, cause.diag.message_primary)

    def saw(self, login, table, *steps):
        """Each step, "before > after", was taken by ``login``."""
        wanted = {(login, table, *step.split(" > ")) for step in steps}
        assert wanted <= self.steps, (wanted - self.steps, self.steps)


@pytest.fixture(autouse=True)
def both():
    """Every statement of the test on one of the three tables is judged."""
    judge = Judge()
    with connection.execute_wrapper(judge):
        yield judge


# --- What is accepted ------------------------------------------------------------


def gives(text="", **values):
    """The Member still lives here with these answers, and the Family writes."""

    def give(form, answers):
        here(form, answers)
        answers["members"][MEMBER] |= values
        answers["additional_information"] = text

    return give


def test_the_familys_answers(response_service, both):
    """New, replaced and withdrawn: changes, reports and requests, and a receipt of
    each response."""
    home = Household(response_service, values={"salutation": "Mr."}).begin()
    home.answer(gives("Please call", prefix="Dr."))
    home.answer(gives("Please write", prefix="Prof."))
    home.answer(gives(prefix="Mr."))
    home.answer(add_person)
    home.answer(remove_person)
    home.answer(moved)
    home.answer(died("2026-08-01"))
    home.answer(here)
    both.saw(
        "web",
        CHANGES,
        "- > unreviewed pending",
        "unreviewed pending > unreviewed superseded",
        "unreviewed pending > unreviewed cancelled",
    )
    both.saw(
        "web",
        REQUESTS,
        "- > current_actionable",
        "current_actionable > superseded",
        "current_actionable > withdrawn",
    )
    both.saw("web", RECEIPTS, "- > queued")
    assert {home.last(name).execution for name in (NEW, MOVED, DECEASED, DATE)} == {
        "cancelled"
    }


def test_answers_that_take_back_what_staff_entered(response_service, both):
    """An answer back at ParishSoft's value, and each report: a By-hand change."""
    home = Household(response_service, values={"salutation": "Mr."}).begin()
    home.answer(gives(prefix="Dr."))
    home.enter("prefix")
    home.answer(gives(prefix="Mr."))
    home.answer(moved)
    home.enter(MOVED)
    home.answer(here)
    home.answer(died("2026-08-01"))
    home.enter(DECEASED, DATE)
    home.answer(here)
    home.answer(add_person)
    form = home.open()  # It still shows the New Member.
    home.enter(NEW, member=ADDED)
    home.send(form, remove_person)
    both.saw("web", CHANGES, "approved pending > approved resolved_external")
    taken = [home.last(name) for name in ("prefix", MOVED, DECEASED, DATE, NEW)]
    assert [row.submitted_value for row in taken] == ["Mr.", False, False, None, None]
    assert {(row.handling, row.execution) for row in taken} == {("manual", "pending")}


def test_a_form_drawn_before_the_reviewed_form(
    response_service, earlier_submits, settings, both
):
    """The same answer again carries the decision to its new row, but no approval
    over a ParishSoft value that Staff accepted."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    home = Household(response_service).begin()
    another = gives(first_name="Another")
    home.answer(another)
    home.decide("first_name", "accept")
    with drawn_before_the_release():
        home.answer(another)
        both.saw(
            "web",
            CHANGES,
            "- > approved pending",
            "approved pending > approved superseded",
        )
        home.refresh(values={"firstName": "Third"})
        home.decide("first_name", "accept")
        home.answer(another)
    both.saw("web", CHANGES, "- > unreviewed conflict")


def test_an_added_value_the_family_turned_down(response_service, both):
    """ParishSoft's own value is a change over one the parish added (#2008)."""
    harness, _, staff, found = prepared(response_service)
    value = parishsoft_nickname(harness)
    add(harness, staff, campaign_of(found), member_form(found, "nickname", "Bobby"))
    again(harness, set_nickname(value))
    (change,) = changes("nickname")
    assert (change.submitted_value, change.current_value) == (value, value)
    both.saw("web", CHANGES, "- > unreviewed pending")


def test_staffs_decisions_and_refreshes(response_service, settings, both):
    """Every decision, on open, entered and conflicting changes, with the refreshes
    that make a Conflict and end one."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    home = Household(response_service).begin()
    home.answer(gives(prefix="Dr.", first_name="Another"))
    home.decide("prefix", "accept")
    home.decide("prefix", "back_to_review")
    home.decide("prefix", "edit", value="Sr.")
    home.decide("prefix", "back_to_review")
    home.decide("prefix", "ignore")
    home.decide("prefix", "back_to_review")
    home.enter("prefix")
    home.decide("prefix", "back_to_review", note="Not typed yet")
    both.saw(
        "web",
        CHANGES,
        "unreviewed pending > approved pending",
        "approved pending > unreviewed pending",
        "unreviewed pending > ignored pending",
        "ignored pending > unreviewed pending",
        "approved pending > approved resolved_external",
        "approved resolved_external > approved pending",
    )
    home.refresh(values={"firstName": "Third"})
    home.decide("first_name", "accept")
    home.decide("first_name", "back_to_review")
    both.saw(
        "web",
        CHANGES,
        "unreviewed conflict > approved pending",
        "approved pending > unreviewed conflict",
    )
    home.decide("first_name", "accept")
    home.refresh(values={"firstName": "Fourth"})
    home.refresh(values={"firstName": "Second"})
    both.saw(
        "worker",
        CHANGES,
        "unreviewed pending > unreviewed conflict",
        "approved pending > unreviewed conflict",
        "unreviewed conflict > unreviewed pending",
    )


def test_an_update_of_parishsoft(confirmed, both):  # noqa: F811
    """Queued and Updated; the refresh that finds it gone makes a Conflict."""
    run(confirmed)
    drained()
    both.saw(
        "worker",
        CHANGES,
        "approved pending > approved queued",
        "approved queued > approved published",
    )
    started, harness = prepare(ministry_source()), confirmed.harness
    with task_login(ServiceRole.WORKER, exact=True):
        promote(*started, harness.campaign, harness.rings)
    both.saw("worker", CHANGES, "approved published > unreviewed conflict")


def test_an_update_that_failed(confirmed, both):  # noqa: F811
    """Failed, then queued again by the plan after it."""
    confirmed.gateway.write_errors = ["write_rejected"] * ATTEMPTS
    run(confirmed)
    drained()
    first = confirmed.first
    first.refresh_from_db()
    entity = plan_entity("member", first.entity_key, [first], contact(first))
    confirmed.plan = plan(confirmed.admin, [first], [entity])
    confirm(confirmed.harness, confirmed.admin, confirmed.plan, confirmed.session)
    run(confirmed)
    both.saw(
        "worker",
        CHANGES,
        "approved queued > approved failed",
        "approved failed > approved queued",
    )


def test_a_value_parishsoft_already_holds(ready, both):  # noqa: F811
    """Marked as updated by its plan; Staff put it back."""
    harness, admin, staff, home, first, _ = ready
    last = matching(first)
    entity = plan_entity("member", first.entity_key, [first, last], contact(first))
    plan(admin, [first, last, home], [entity])
    both.saw("worker", CHANGES, "approved pending > approved published")
    last.refresh_from_db()
    decide(harness, staff, [last], "back_to_review", note="Not there")
    both.saw("web", CHANGES, "approved published > approved pending")
    mark(harness, staff, [home])


def test_the_follow_up_of_a_request(response_service, both):
    """Accepted and handled by Staff; then the Family writes another."""
    home = Household(response_service).begin()
    home.answer(gives("Please call"))
    item = AdditionalInformationItem.objects.get()
    with web_login():
        store = home.harness.service.store
        follow_up(store, home.staff, item, done=True, note="Called")
    home.answer(gives("Please write"))
    both.saw(
        "web",
        REQUESTS,
        "current_actionable > current_actionable, follow up",
        "current_actionable, follow up > current_actionable, done",
        "current_actionable, done > superseded, done",
    )


def test_testing_answers_are_deleted_at_go_live(response_service, both):
    """Go-live's cleanup deletes the rehearsal's rows of all three tables."""
    home = Household(response_service).begin(live=False)
    home.answer(gives("Please call", first_name="Another"))
    activate_response_service(home.harness)
    assert {table for _, table, _, now in both.steps if now == "-"} == set(TABLES)
    assert not ProposedChange.objects.exists()


# --- What is refused -------------------------------------------------------------

OTHER = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
WEB, WORKER = ServiceRole.WEB, ServiceRole.WORKER

NO_OWNER = "Proposal field has no admitted response owner"
DIFFERS = "Proposal differs from its immutable response"
MINTED = "New proposal cannot mint execution outcomes"
SOURCE = "Proposal comparison differs from its validation source"
CARRIED = "Proposal review state requires the same prior intent"
REVIEWED = "New proposal review state must be unreviewed"
BASELINE = "Proposal baseline requires exact source or prior intent"
MERGE = "Proposal execution differs from its derived merge state"
STALE = "Proposal reconciliation must return a stale accepted approval to review"
IMMUTABLE = "Proposal history and terminal outcomes are immutable"
WRITTEN = "Follow-up text and disposition history are immutable"
VERSION = "Response detail must advance its version"
UNORDERED = "Response detail requires ordered admission"
UNFENCED = "Proposal reconciliation requires fenced protected source"
UNCHECKED = "An updated change becomes a Conflict only with its refresh check"


def aside(statement, params=()):
    """Run ``statement`` in this transaction with every trigger off; its rows."""
    with schema_owner(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(statement, params)
        found = cursor.fetchall() if cursor.description else None
        cursor.execute("SET LOCAL session_replication_role = origin")
    return found


def send(statement, params=()):
    """Run one statement on the test's login, which ``both`` judges."""
    with connection.cursor() as cursor:
        cursor.execute(statement, params)


def store(table, row):
    """Insert ``row``, a dictionary of every column."""
    send(
        f'INSERT INTO "{table}" SELECT * FROM '
        f"jsonb_populate_record(NULL::public.{table}, %s::jsonb)",
        [json.dumps(row)],
    )


def store_again(table, row, forged):
    """Store a deleted row again, which is accepted, undo it, and store it forged."""
    with transaction.atomic():
        store(table, row)
        transaction.set_rollback(True)
    store(table, row | forged)


def inserted(table=CHANGES, of="first_name", **forged):
    """The stored row (of a change, that of the field ``of``) is inserted again,
    forged."""

    def act():
        [(row,)] = aside(
            f"DELETE FROM public.{table} t WHERE coalesce(to_jsonb(t)->>'field',%s)=%s"
            " RETURNING to_jsonb(t)::text",
            [of, of],
        )
        store_again(table, json.loads(row), forged)

    return act


def unchanged():
    """A change to the last name that the Family left as it was."""
    name = Submission.objects.latest("family_version").answers["members"][MEMBER]
    name = name["last_name"]
    values = dict.fromkeys(("submitted_value", "baseline_value", "current_value"), name)
    inserted(**values, field="last_name")()


def updated(assign, *params, table=CHANGES, before=None):
    """The stored row is updated, after ``before`` was put into it aside."""

    def act():
        if before:
            aside(f"UPDATE public.{table} SET {before}")
        send(f'UPDATE "{table}" SET {assign}', params)

    return act


def deleted(table):
    """The stored row is deleted."""
    return lambda: send(f'DELETE FROM "{table}"')


class Case(NamedTuple):
    """One forged statement: its refusal, its login (None is the schema's owner),
    the act, the answer before it and whether it has the ordered lock."""

    message: str
    login: ServiceRole | None
    act: object
    answer: object = gives("Please call", first_name="Another")
    ordered: bool = True


# One fault of each step of a new change, in the guard's order.
IN_ORDER = [
    (NO_OWNER, {"field": "shoe_size"}),
    (DIFFERS, {"actor_id": OTHER}),
    (MINTED, {"superseded_by_id": OTHER}),
    (SOURCE, {"current_value": "Nobody"}),
    (REVIEWED, {"decision": "approved"}),
    (BASELINE, {"baseline_value": "Somebody"}),
    (MERGE, {"execution": "conflict"}),
]
CASES = {
    # A new row.
    "no response": Case(
        "Response detail has no immutable parent", WEB, inserted(submission_id=OTHER)
    ),
    "no such field": Case(NO_OWNER, WEB, inserted(field="shoe_size")),
    "no such Member": Case(NO_OWNER, WEB, inserted(entity_key="99")),
    "no death date": Case(
        "Omitted terminal date cannot request source clearing",
        WEB,
        inserted(of=DECEASED, field=DATE, submitted_value=None),
        died(),
    ),
    "another value": Case(DIFFERS, WEB, inserted(submitted_value="Nobody")),
    "another actor": Case(DIFFERS, WEB, inserted(actor_id=OTHER)),
    "another source": Case(DIFFERS, WEB, inserted(current_source_id=OTHER)),
    "another handling": Case(DIFFERS, WEB, inserted(handling="manual")),
    "queued at once": Case(MINTED, WEB, inserted(execution="queued")),
    "replaced at once": Case(MINTED, WEB, inserted(superseded_by_id=OTHER)),
    "another current value": Case(SOURCE, WEB, inserted(current_value="Nobody")),
    "approved at once": Case(REVIEWED, WEB, inserted(decision="approved")),
    "edited at once": Case(REVIEWED, WEB, inserted(admin_value_set=True)),
    "another baseline": Case(BASELINE, WEB, inserted(baseline_value="Nobody")),
    "nothing changed": Case(
        "Unchanged values cannot create actionable proposals", WEB, unchanged
    ),
    "no conflict": Case(MERGE, WEB, inserted(execution="conflict")),
    "another text": Case(
        "Follow-up requires the submitted text", WEB, inserted(REQUESTS, text="No")
    ),
    "a new change without the lock": Case(UNORDERED, WEB, inserted(), ordered=False),
    # A stored one.
    "no lock": Case(
        UNORDERED,
        WEB,
        updated("decision='ignored', version=version+1"),
        ordered=False,
    ),
    "another answer": Case(
        IMMUTABLE,
        None,
        updated("submitted_value='\"Nobody\"', version=version+1"),
    ),
    "a withdrawn change": Case(
        IMMUTABLE,
        WEB,
        updated(
            "decision='ignored', version=version+1", before="execution='cancelled'"
        ),
    ),
    "a decision without its review": Case(
        "Proposal replacement requires a new final Family response",
        WEB,
        updated("decision='approved', version=version+1"),
    ),
    "queued without a plan": Case(
        "Proposal publication requires its confirmed plan and outcome",
        WORKER,
        updated("execution='queued', version=version+1"),
    ),
    "a source without its lease": Case(
        UNFENCED,
        WORKER,
        updated("current_source_id=%s, version=version+1", OTHER),
    ),
    "a Conflict without its check": Case(
        UNCHECKED,
        WORKER,
        updated(
            "execution='conflict', version=version+1", before="execution='published'"
        ),
    ),
    "a change at its version": Case(VERSION, None, updated("decision='ignored'")),
    # Updates with several faults: the first in the guard's order is named, before
    # the check, the source and the version.
    "another answer first": Case(
        IMMUTABLE,
        None,
        updated(
            "submitted_value='\"Nobody\"', execution='conflict'",
            before="execution='published'",
        ),
    ),
    "the check first": Case(
        UNCHECKED,
        WORKER,
        updated(
            "execution='conflict', current_source_id=%s",
            OTHER,
            before="execution='published'",
        ),
    ),
    "the source first": Case(UNFENCED, WORKER, updated("current_source_id=%s", OTHER)),
    "a request at its version": Case(
        VERSION, WEB, updated("follow_up_needed=true", table=REQUESTS)
    ),
    "a request's actor": Case(
        WRITTEN,
        None,
        updated("actor_id=%s, version=version+1", OTHER, table=REQUESTS),
    ),
    "a withdrawn request": Case(
        WRITTEN,
        WEB,
        updated(
            "disposition='current_actionable', version=version+1",
            table=REQUESTS,
            before="disposition='withdrawn'",
        ),
    ),
    "a receipt": Case(
        "Receipt intent is immutable",
        None,
        updated("disposition=disposition", table=RECEIPTS),
    ),
    # A deletion.
    "a live change deleted": Case(
        "Response detail deletion requires its retention owner", None, deleted(CHANGES)
    ),
    "a sent receipt deleted": Case(
        "Receipt deliveries require journaled cleanup", None, deleted(RECEIPTS)
    ),
}


def test_every_refusal_of_the_old_guard_is_asked_about():
    """Each message of the guard before 0308 has a forged case, or its own test."""
    known = re.findall(r"RAISE EXCEPTION '([^']*)'", DERIVED_BEFORE_0308)
    assert len(known) == len(set(known)) == 24
    assert set(known) == {case.message for case in CASES.values()} | {CARRIED, STALE}


@contextmanager
def ordered(login):
    """One transaction with the ordered lock on ``login``."""
    role = task_login(login, exact=True, reconnect=True) if login else nullcontext()
    with role, work_transaction():
        yield


def forge(harness, case):
    """Answer the form, and take the case's forged step."""
    Household(harness).begin().answer(case.answer)
    if case.ordered:
        with ordered(case.login):
            case.act()
    else:
        with task_login(case.login, exact=True, reconnect=True), transaction.atomic():
            case.act()


@pytest.mark.parametrize("name", CASES)
def test_a_forged_statement_is_refused(response_service, name):
    """Under both guards, for the same reason."""
    case = CASES[name]
    with pytest.raises(DatabaseError, match=re.escape(case.message)) as refused:
        forge(response_service, case)
    assert refused.value.__cause__.sqlstate == "23514"


@pytest.mark.parametrize("at", range(len(IN_ORDER)))
def test_the_first_fault_of_a_new_change_is_named(response_service, at):
    """With every later one beside it."""
    faults = {name: value for _, one in IN_ORDER[at:] for name, value in one.items()}
    case = Case(IN_ORDER[at][0], WEB, inserted(**faults))
    with pytest.raises(DatabaseError, match=re.escape(case.message)):
        forge(response_service, case)


def test_a_carried_decision_is_the_change_befores(response_service, earlier_submits):
    """A form drawn before the reviewed form, whose change says approved where the
    one before it is not."""
    home = Household(response_service).begin()
    home.answer(gives(first_name="Another"))
    with drawn_before_the_release():
        home.answer(gives(first_name="Another"))
    first, last = home.changes("first_name")
    assert first.superseded_by_id == last.pk
    with pytest.raises(DatabaseError, match=CARRIED), ordered(WEB):
        aside(
            f"UPDATE public.{CHANGES} SET execution='pending', superseded_by_id=NULL"
            " WHERE id=%s",
            [first.pk],
        )
        [(row,)] = aside(
            f"DELETE FROM public.{CHANGES} t WHERE id=%s RETURNING to_jsonb(t)::text",
            [last.pk],
        )
        store_again(CHANGES, json.loads(row), {"decision": "approved"})


def test_a_refresh_never_decides(response_service, monkeypatch):
    """A promotion that also ignores the change it compares again."""
    home = Household(response_service).begin()
    home.answer(gives(first_name="Another"))
    found = reconciliation._proposal_updates

    def deciding(*args, **options):
        """The refresh's updates, each with a decision."""
        for row, current, execution, _ in found(*args, **options):
            yield row, current, execution, "ignored"

    monkeypatch.setattr(reconciliation, "_proposal_updates", deciding)
    with pytest.raises(DatabaseError, match=STALE):
        home.refresh(values={"firstName": "Third"})


# A forged case that each part alone refuses.
ALONE = {
    "stewardship_new_change_guard_v1": "another actor",
    "stewardship_new_change_merge_guard_v1": "approved at once",
    "stewardship_change_publication_guard_v1": "queued without a plan",
    "stewardship_change_reconciliation_guard_v1": "a source without its lease",
    "stewardship_change_web_guard_v1": "a decision without its review",
}


def without_the_call(part):
    """The functions with ``part`` called by none of them."""
    text, calls = re.subn(rf"PERFORM public\.{part}\([^)]*\);", "", SPLIT)
    assert calls == 1
    return text


@pytest.mark.parametrize("part", DERIVED_PARTS)
def test_a_part_left_out_is_noticed(response_service, both, part):
    """Without the call of the part the forged statement above gets by, and the
    comparison fails."""
    both.now = without_the_call(part)
    with pytest.raises(AssertionError, match=DIFFER):
        forge(response_service, CASES[ALONE[part]])


# --- The migration ---------------------------------------------------------------

PARTS = {name: f"public.{name}({types})" for name, types in DERIVED_PARTS.items()}
GUARD = f"public.{DERIVED}()"
FIRST, MERGED, *_, LAST = PARTS.values()
NOT_WRITTEN = ": the six functions of the changes' guard are not installed as written"
NOT_KEPT = " changed the changes' guard's grants, owner or settings"
NOT_FOR_ALL = ": not every login may run stewardship_"
NOT_THE_TRIGGER = ": the changes' guard is not the trigger on all three tables"
TRIGGERS = {
    CHANGES: "stewardship_proposed_change_guard",
    REQUESTS: "stewardship_additional_information_guard",
    RECEIPTS: "stewardship_submission_receipt_guard",
}


def installed(cursor):
    """The six functions: text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner, proacl::text FROM pg_proc "
        "WHERE proname=ANY(%s) ORDER BY oid::regprocedure::text",
        [[DERIVED, *DERIVED_PARTS]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_the_file_says():
    """The whole file runs over 0252's guard."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SPLIT)
        expected = installed(cursor)
        assert len(expected) == 6
        cursor.execute(DERIVED_BEFORE_0308)
        for part in PARTS.values():
            cursor.execute(f"DROP FUNCTION {part}")
        cursor.execute(FROZEN)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


def without(text):
    """The six functions with ``text`` taken out of them."""
    assert SPLIT.count(text) == 1
    return SPLIT.replace(text, "")


REFUSED = {
    "whole guard": (DERIVED_BEFORE_0308, NOT_WRITTEN),
    "a rule out": (
        without("OR NEW.actor_id IS DISTINCT FROM response.family_id"),
        NOT_WRITTEN,
    ),
    **{f"{part} not called": (without_the_call(part), NOT_WRITTEN) for part in PARTS},
    "definer": (f"ALTER FUNCTION {LAST} SECURITY DEFINER", NOT_WRITTEN),
    "stable": (f"ALTER FUNCTION {MERGED} STABLE", NOT_WRITTEN),
    "path": (f"ALTER FUNCTION {FIRST} SET search_path TO public", NOT_WRITTEN),
    "part gone": (f"DROP FUNCTION {LAST}", NOT_WRITTEN),
    "second definition": (
        "CREATE FUNCTION public.stewardship_change_web_guard_v1(uuid) RETURNS int"
        " LANGUAGE sql AS 'SELECT 1'",
        NOT_WRITTEN,
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {GUARD} TO other_3904", NOT_KEPT),
    "owner": (f"ALTER FUNCTION {GUARD} OWNER TO other_3904", NOT_KEPT),
    "part's owner": (f"ALTER FUNCTION {MERGED} OWNER TO other_3904", NOT_FOR_ALL),
    "part's grants": (f"REVOKE EXECUTE ON FUNCTION {LAST} FROM PUBLIC", NOT_FOR_ALL),
    **{
        f"{trigger} off": (
            f"ALTER TABLE public.{table} DISABLE TRIGGER {trigger}",
            NOT_THE_TRIGGER,
        )
        for table, trigger in TRIGGERS.items()
    },
    **{
        f"{trigger} on insert only": (
            f"CREATE OR REPLACE TRIGGER {trigger} BEFORE INSERT ON public.{table}"
            f" FOR EACH ROW EXECUTE FUNCTION {GUARD}",
            NOT_THE_TRIGGER,
        )
        for table, trigger in TRIGGERS.items()
    },
    "trigger on one column": (
        f"CREATE OR REPLACE TRIGGER {TRIGGERS[CHANGES]}"
        f" BEFORE INSERT OR DELETE OR UPDATE OF decision ON public.{CHANGES}"
        f" FOR EACH ROW EXECUTE FUNCTION {GUARD}",
        NOT_THE_TRIGGER,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes on 0308's functions, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3904")
        cursor.execute(SPLIT)
        cursor.execute(ACL)
        cursor.execute(CHECK_BLOCK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0308{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK_BLOCK)
        transaction.set_rollback(True)
