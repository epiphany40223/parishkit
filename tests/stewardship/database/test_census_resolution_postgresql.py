"""Staff and Admin resolve By-hand census changes under the real web role (#528).

Migration 0060 (``schema/migrations/0060_census_resolution.sql``) adds the
resolution history and lets the web login apply exactly what a resolution
row records. These tests run the worklist's Entered by hand, Ignore and
Back to review through its service (``decide_census_changes``) and the SQL
guards as installed, and check the file's own DO block against the guard's
previous body. The resolution service the retired ``pk-admin census
resolve`` used, whose Ignore and reopening of an Ignore were resolutions
rather than reviews, went with it (#2780); the guard still admits those
rows, as the forged ones below show.
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.census_review import (
    BulkStale,
    decide_census_changes,
)
from parishkit.stewardship.responses.models import ProposalResolution, ProposedChange

from ..policy_factory import address as rule
from .campaign_builders import change
from .census_decisions import decide, fresh, mark
from .earlier_guards import definition_before
from .response_builders import activate_response_service, start, submit_live
from .task_logins import task_login
from .test_hide_gone_members_postgresql import definition
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

ROOT = Path(__file__).resolve().parents[3]
FROZEN = ROOT / "src/parishkit/stewardship/schema/migrations/0060_census_resolution.sql"
GUARDS = ROOT / "src/parishkit/stewardship/schema/guards.sql"


def prepared(harness):
    """A live response with a By-hand address row and an automatic name row,
    plus an Administrator and a Staff member with current policy."""
    start(harness)
    harness = activate_response_service(harness)
    submit_live(harness)
    admin = user("admin@example.org")
    store = harness.service.store
    change(
        store,
        store.active(),
        admin.pk,
        [
            {"operation": "add", "section": "login_rules", **item}
            for item in (rule("staff@example.org", ("staff",)),)
        ],
    )
    staff = user("staff@example.org")
    rows = {row.field: row for row in ProposedChange.objects.all()}
    return harness, admin.pk, staff.pk, rows["home_address"], rows["first_name"]


def leader(harness, admin):
    """A Ministry leader with current policy, who never sees census changes."""
    store = harness.service.store
    change(
        store,
        store.active(),
        admin,
        [
            {
                "operation": "add",
                "section": "login_rules",
                **rule("leader@example.org", ("ministry_leader",)),
            }
        ],
    )
    return user("leader@example.org").pk


# The worklist action for each step these tests take.
ACTIONS = {
    "entered": "entered_by_hand",
    "ignored": "ignore",
    "reopened": "back_to_review",
}


def resolve(
    harness, actor, proposal, action, *, version=None, key=None, note="", accept=True
):
    """Take one worklist step on ``proposal`` through its service on the
    restricted web login; returns the row it recorded.

    Entered by hand follows an Accept (strict phase order, #1890: the old
    one-step mark of a To review change is refused), so an ``entered`` with
    no ``version`` first accepts a change still To review, as Staff now do,
    unless ``accept`` is False. ``proposal`` is refreshed from the database
    then. Ignore and Back to review of an open change record reviews.
    """
    stored = ProposedChange.objects.get(pk=proposal.pk)
    waiting = (stored.decision, stored.execution) == ("unreviewed", "pending")
    if action == "entered" and version is None and accept and waiting:
        decide_one(harness, actor, stored, "accept", stored.version, uuid4(), "")
        proposal.refresh_from_db()
    expected = proposal.version if version is None else version
    return decide_one(harness, actor, proposal, ACTIONS[action], expected, key, note)


def decide_one(harness, actor, proposal, action, version, key, note):
    """One worklist decision on one change through its service, as web."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        [recorded] = decide_census_changes(
            harness.service.store,
            actor,
            action,
            {proposal.pk: version},
            note=note,
            request_key=key or uuid4(),
        )
        return recorded


def test_staff_enter_a_by_hand_change_with_history_and_audit(response_service):
    """Entered in ParishSoft makes the change final, keeps who, when and the
    note, and is audited with versions only; a repeated request is one row."""
    harness, _, staff, home, _ = prepared(response_service)
    key = uuid4()
    first = resolve(harness, staff, home, "entered", key=key, note="Typed it in")
    again = resolve(harness, staff, home, "entered", key=key, note="Typed it in")
    assert again.pk == first.pk and ProposalResolution.objects.count() == 1
    home.refresh_from_db()
    assert (
        home.execution == "resolved_external"
        and home.version == first.expected_version + 1
    )
    assert first.actor_id == staff and first.note == "Typed it in" and first.created_at
    # The Accept before the mark (#1890) is audited too; this is the mark's.
    event = AuditEvent.objects.get(
        event_type="census_change_updated", subject_id=first.pk
    )
    assert AuditContext.objects.get(event=event).context == {
        "outcome": "changed",
        "before_version": first.expected_version,
        "after_version": first.expected_version + 1,
    }
    # Final: nothing more may be recorded on it.
    for action in ("entered", "ignored"):
        with pytest.raises(ValueError):
            resolve(harness, staff, home, action)


def test_service_refuses_automatic_stale_and_rebound_requests(
    response_service, settings
):
    """An automatic change is the Administrator's to publish while the update
    is on, a stale version is refused, and a request key cannot be reused for
    another intent."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    harness, admin, staff, home, name = prepared(response_service)
    with pytest.raises(ValueError):
        resolve(harness, admin, name, "entered")
    with pytest.raises(BulkStale):
        resolve(harness, staff, home, "entered", version=home.version + 1)
    key = uuid4()
    resolve(harness, staff, home, "ignored", key=key)
    with pytest.raises(ValueError):
        resolve(harness, staff, home, "ignored", key=key, note="changed")
    with pytest.raises(ValueError):
        resolve(harness, staff, home, "entered", note="x" * 2001)


def forge(harness, proposal, actor, action, *, version=None):
    """Insert a resolution and apply its result directly, as the web login,
    bypassing the service, inside one transaction."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        work_transaction(),
        connection.cursor() as cursor,
    ):
        expected = proposal.version if version is None else version
        cursor.execute(
            "INSERT INTO stewardship_proposal_resolution (id,correlation_id,"
            "actor_id,proposal_id,expected_version,request_key,action,note) "
            "VALUES (gen_random_uuid(),gen_random_uuid(),%s,%s,%s,"
            "gen_random_uuid(),%s,'')",
            [actor, proposal.pk, expected, action],
        )


# The guard's own refusal, not its result and audit check's.
REFUSED = "lacks current authority, version or state"


@pytest.mark.parametrize("case", ["stale", "staff_reopen", "unknown"])
def test_sql_refuses_a_forged_resolution(response_service, case):
    """The resolution guard holds even when the service is bypassed."""
    harness, _, staff, home, _ = prepared(response_service)
    target, actor, action, version = {
        "stale": (home, staff, "entered", home.version + 1),
        "staff_reopen": (home, staff, "reopened", None),
        "unknown": (home, uuid4(), "ignored", None),
    }[case]
    if case == "staff_reopen":
        resolve(harness, staff, home, "ignored")
        target = ProposedChange.objects.get(pk=home.pk)
    with pytest.raises(DatabaseError, match=REFUSED):
        forge(harness, target, actor, action, version=version)


@pytest.mark.parametrize(
    ("decision", "execution", "action"),
    [
        ("unreviewed", "pending", "entered"),
        ("ignored", "pending", "entered"),
        ("approved", "conflict", "entered"),
        ("approved", "failed", "entered"),
        ("approved", "queued", "entered"),
        ("approved", "published", "entered"),
        ("approved", "resolved_external", "entered"),
        ("unreviewed", "pending", "ignored"),
        ("approved", "pending", "ignored"),
        ("approved", "conflict", "ignored"),
    ],
)
def test_sql_refuses_an_automatic_change_not_accepted_and_pending(
    response_service, decision, execution, action
):
    """The guard takes Entered by hand on an Automatic change only once it is
    accepted, out of conflict, in no update run and not already written or marked,
    and never an Ignore, whose record is a review (#3713)."""
    from .test_publication_plans_postgresql import owner

    harness, admin, _, _, name = prepared(response_service)
    assert name.handling == "api"
    owner(
        "UPDATE stewardship_proposed_change SET decision=%s, execution=%s WHERE id=%s",
        [decision, execution, name.pk],
    )
    with pytest.raises(DatabaseError, match=REFUSED):
        forge(harness, name, admin, action)
    assert not ProposalResolution.objects.exists()


def test_an_accepted_automatic_change_is_entered_by_hand(response_service, settings):
    """Accepted and pending, an Automatic change takes the mark with its result
    and audit, from Staff too, and Back to review undoes it (#3713). Without
    them it cannot commit. While the site's ParishSoft update is on, which SQL
    cannot know, the service refuses the mark."""
    harness, _, staff, _, name = prepared(response_service)
    decide(harness, staff, [name], "accept")
    name = fresh(name)
    assert (name.handling, name.decision, name.execution) == (
        "api",
        "approved",
        "pending",
    )
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    with pytest.raises(ValueError, match="cannot be resolved that way"):
        resolve(harness, staff, name, "entered")
    assert not ProposalResolution.objects.exists()
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = False
    with pytest.raises(DatabaseError, match="result and audit"):
        forge(harness, name, staff, "entered")
    mark(harness, staff, [name])
    marked = fresh(name)
    assert (marked.decision, marked.execution, marked.version) == (
        "approved",
        "resolved_external",
        name.version + 1,
    )
    decide(harness, staff, [marked], "back_to_review", note="Not typed yet")
    undone = fresh(marked)
    assert (undone.decision, undone.execution) == ("approved", "pending")


def test_sql_refuses_a_resolution_without_its_result_or_audit(response_service):
    """A resolution row alone, with no proposal change or audit, cannot commit."""
    harness, _, staff, home, _ = prepared(response_service)
    from .test_publication_plans_postgresql import approve

    # Accepted, so only the missing result and audit refuse it (#1890).
    home = approve(home)
    with pytest.raises((IntegrityError, DatabaseError), match="result and audit"):
        forge(harness, home, staff, "entered")
    assert ProposalResolution.objects.count() == 0


def test_web_cannot_change_a_decision_without_a_resolution(response_service):
    """The web login's new decision grant is usable only with its paired row."""
    harness, _, _, home, _ = prepared(response_service)
    with (
        pytest.raises((IntegrityError, DatabaseError)),
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        work_transaction(),
    ):
        ProposedChange.objects.filter(pk=home.pk).update(
            decision="ignored", version=home.version + 1
        )
    home.refresh_from_db()
    assert home.decision == "unreviewed"


def test_resolution_history_is_immutable(response_service):
    """A recorded resolution can never be changed or removed."""
    harness, _, staff, home, _ = prepared(response_service)
    resolution = resolve(harness, staff, home, "entered", note="Typed it in")
    for statement in (
        "UPDATE stewardship_proposal_resolution SET note='rewritten' WHERE id=%s",
        "DELETE FROM stewardship_proposal_resolution WHERE id=%s",
    ):
        with (
            pytest.raises((IntegrityError, DatabaseError)),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement, [resolution.pk])


def old_guard():
    """The derived guard as it was before 0060, rebuilt from the baseline by
    removing the resolution branch this migration added."""
    text = GUARDS.read_text(encoding="utf-8")
    start_at = text.index(
        "CREATE FUNCTION public.stewardship_response_derived_guard_v1()"
    )
    body = text[start_at : text.index("$$;", start_at) + 3]
    branch = re.search(
        r"                -- A Staff or Administrator resolution \(#528\).*?"
        r"                   AND \(NEW\.decision<>OLD\.decision\n"
        r"                   OR NEW\.execution NOT IN",
        body,
        re.S,
    )
    assert branch, "the resolution branch is in the baseline"
    old = body.replace(branch[0], "                IF NEW.execution NOT IN", 1)
    # The branch's closing parentheses: since 0133 (#1737) two more, for the
    # Entered by hand alternative the removed branch opens.
    old = old.replace(
        "successor.submission_id=later.id))\n                   ))))\n",
        "successor.submission_id=later.id))\n                   )\n",
        1,
    )
    assert "stewardship_proposal_resolution" not in old
    return old.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


class Rollback(Exception):
    """Ends a check that must leave the database as it found it."""


def test_migration_self_check_refuses_the_old_guard_and_installs_the_new():
    """The DO block fails on the previous guard body; the whole file, run on
    a database with that body and no resolution table, installs both."""
    text = FROZEN.read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    with connection.cursor() as cursor:
        cursor.execute(check)
        with (
            pytest.raises(DatabaseError, match="lacks the resolution branch"),
            transaction.atomic(),
        ):
            cursor.execute(old_guard())
            cursor.execute(check)
        with pytest.raises(Rollback), transaction.atomic():
            cursor.execute(old_guard())
            cursor.execute("DROP TABLE stewardship_proposal_resolution")
            cursor.execute(
                "DROP FUNCTION stewardship_proposal_resolution_guard_v1(),"
                " stewardship_proposal_resolution_effect_v1()"
            )
            cursor.execute(text)
            cursor.execute(
                "SELECT prosrc LIKE '%%stewardship_proposal_resolution r%%'"
                " FROM pg_proc WHERE proname='stewardship_response_derived_guard_v1'"
            )
            assert cursor.fetchone() == (True,)
            raise Rollback


def resubmit(harness):
    """The Family answers again with a different first name, superseding
    the earlier proposal through the existing replacement path."""
    from .response_builders import answers_for, respond
    from .role_grants import web_login
    from .test_ministry_responses_postgresql import revisit

    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Requested again"
        return respond(harness, form, answers)


def test_the_replacement_path_cannot_change_a_decision(response_service, monkeypatch):
    """The web login's decision grant (for resolutions) is not usable on the
    older replacement path: a later response's supersession that also
    changes the decision is refused (#811 review), while the same
    resupersession unchanged is accepted."""
    from django.db.models import QuerySet

    harness, _, _, _, name = prepared(response_service)
    original = QuerySet.update

    def forged(self, **values):
        """Also flip the decision when a proposal's execution changes."""
        if self.model is ProposedChange and "execution" in values:
            values = values | {"decision": "ignored"}
        return original(self, **values)

    with monkeypatch.context() as patch:
        patch.setattr(QuerySet, "update", forged)
        with pytest.raises(DatabaseError, match="Proposal replacement requires"):
            resubmit(harness)
    name.refresh_from_db()
    assert name.execution == "pending" and name.decision == "unreviewed"
    resubmit(harness)
    name.refresh_from_db()
    assert name.execution == "superseded" and name.decision == "unreviewed"


def forge_pair(proposal, actor, action, assignments):
    """A valid resolution row, then a proposal UPDATE that differs from it,
    in one transaction as the web login."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        work_transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO stewardship_proposal_resolution (id,correlation_id,"
            "actor_id,proposal_id,expected_version,request_key,action,note) "
            "VALUES (gen_random_uuid(),gen_random_uuid(),%s,%s,%s,"
            "gen_random_uuid(),%s,'Because')",
            [actor, proposal.pk, proposal.version, action],
        )
        cursor.execute(
            f"UPDATE stewardship_proposed_change SET {assignments},"
            " version=version+1 WHERE id=%s",
            [proposal.pk],
        )


@pytest.mark.parametrize(
    ("action", "assignments"),
    [
        ("ignored", "decision='ignored', execution='resolved_external'"),
        ("entered", "execution='resolved_external', decision='ignored'"),
        ("ignored", "decision='ignored', admin_value_set=true, admin_value='\"x\"'"),
        ("entered", "execution='resolved_external', current_value='\"x\"'"),
        ("ignored", "decision='ignored', current_available=NOT current_available"),
    ],
)
def test_sql_refuses_an_update_that_differs_from_its_resolution(
    response_service, action, assignments
):
    """A valid resolution row admits exactly its own result, nothing more."""
    harness, _, staff, home, _ = prepared(response_service)
    # Refused by the guard, or, for a column the web login may not update at
    # all, by its grants.
    with pytest.raises(DatabaseError):
        forge_pair(home, staff, action, assignments)
    home.refresh_from_db()
    assert (home.execution, home.decision) == ("pending", "unreviewed")


def test_leaders_testing_responses_and_gated_campaigns_are_refused(
    response_service, google
):
    """A Ministry-leader-only actor, a Testing response and a work-gated
    campaign are refused by the service and by SQL."""
    from parishkit.stewardship.campaigns.runtime_models import CampaignWorkGate

    from .test_ministry_exports_postgresql import leader

    harness, admin, staff, home, _ = prepared(response_service)
    _, head, _, _ = leader(harness, google)
    with pytest.raises(PermissionError):
        resolve(harness, head, home, "entered")
    with pytest.raises((IntegrityError, DatabaseError)):
        forge_pair(home, head, "entered", "execution='resolved_external'")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_campaign_work_gate DISABLE TRIGGER USER"
        )
        CampaignWorkGate.objects.create(
            campaign=harness.campaign,
            request_id=uuid4(),
            initiated_by_id=uuid4(),
            state="preparing",
        )
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE stewardship_campaign_work_gate ENABLE TRIGGER USER")
    with pytest.raises(PermissionError):
        resolve(harness, staff, home, "entered")
    with pytest.raises((IntegrityError, DatabaseError)):
        forge_pair(home, staff, "entered", "execution='resolved_external'")
    assert ProposalResolution.objects.count() == 0
    # The page offers no Record outcome while the campaign is held, and
    # says why; the list still reads.
    from .auth_builders import signed_in
    from .test_information_followup_postgresql import search

    google[0]["email"] = "admin@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    response, body = search(browser, "/admin/reports/census/", {"status": "all"})
    assert response.status_code == 200 and b"Other campaign work" in body
    assert b'name="resolve"' not in body and b"census-enter-dialog" not in body


def test_an_ended_rehearsals_responses_take_no_resolution(response_service):
    """A Testing response's proposals are refused by the service and SQL once
    its rehearsal ended (#3151; while it is open, see
    ``test_testing_review_actions_postgresql.py``)."""
    harness = response_service
    start(harness)
    submit_live(harness)
    admin = user("admin@example.org").pk
    home = ProposedChange.objects.get(field="home_address")
    assert home.submission.mode != "live"
    campaign_id = harness.campaign.pk
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
    with pytest.raises(ProposedChange.DoesNotExist):
        resolve(harness, admin, home, "entered")
    with pytest.raises((IntegrityError, DatabaseError)):
        forge_pair(home, admin, "entered", "execution='resolved_external'")


def test_reopen_takes_an_optional_note(response_service):
    """Undoing an Ignore takes an optional note (#1889), in SQL and on the
    worklist (a review there); a blank one is no note."""

    class Admitted(Exception):
        """Rolls back a resolution the guard admitted."""

    harness, admin, staff, home, _ = prepared(response_service)
    resolve(harness, staff, home, "ignored")
    home.refresh_from_db()
    # The guard is a BEFORE INSERT trigger, so the row is admitted once the
    # statement returns; raising then rolls it back unrecorded.
    with (
        pytest.raises(Admitted),
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        work_transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO stewardship_proposal_resolution (id,correlation_id,"
            "actor_id,proposal_id,expected_version,request_key,action,note) "
            "VALUES (gen_random_uuid(),gen_random_uuid(),%s,%s,%s,"
            "gen_random_uuid(),'reopened',E'\\t\\n ')",
            [admin, home.pk, home.version],
        )
        raise Admitted
    resolve(harness, admin, home, "reopened", note="   ")
    home.refresh_from_db()
    assert (home.decision, home.execution) == ("unreviewed", "pending")


# --- An Automatic change Entered by hand (#3713, frozen 0262) --------------------

RULE = "stewardship_proposal_resolution_guard_v1"
MIGRATION = FROZEN.with_name("0262_automatic_by_hand.sql").read_text(encoding="utf-8")
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
EARLIER = definition_before("0262", RULE)
CONDITION = """\
       -- An open Automatic change takes no Ignore here (its Ignore is a
       -- review). It takes Entered by hand since #3713, under the rule after
       -- this one: whether a person or the ParishSoft update carries it
       -- depends on whether that update is on, which only the service can
       -- know.
       OR (open_state AND NEW.action='ignored'
"""


def installed(cursor):
    """The guard as installed: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [RULE],
    )
    return cursor.fetchall()


def test_only_one_condition_of_0262_is_new():
    """The frozen body is the newest earlier one with that condition changed."""
    new = definition(MIGRATION, RULE)
    assert new.count(CONDITION) == 1
    earlier = "       OR (open_state AND NEW.action IN ('entered','ignored')\n"
    assert new.replace(CONDITION, earlier).strip() == EARLIER.strip()


def test_0262_upgrades_to_what_a_fresh_install_has():
    """On the earlier body, the whole file installs exactly what migrating an empty
    database installed."""
    with transaction.atomic(), connection.cursor() as cursor:
        new = installed(cursor)
        cursor.execute(EARLIER)
        assert len(new) == 1 and installed(cursor) != new
        cursor.execute(MIGRATION)
        assert installed(cursor) == new
        transaction.set_rollback(True)


def test_a_change_accepted_before_0262_takes_the_mark_after_it(response_service):
    """The upgrade needs no stored change rewritten: one accepted under the earlier
    guard, which refused its mark, takes it once the file has run."""
    harness, _, staff, _, name = prepared(response_service)
    with connection.cursor() as cursor:
        cursor.execute(EARLIER)
    try:
        decide(harness, staff, [name], "accept")
        name = fresh(name)
        with pytest.raises(DatabaseError, match=REFUSED):
            mark(harness, staff, [name])
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(MIGRATION)
    assert fresh(name).version == name.version
    mark(harness, staff, [name])
    assert fresh(name).execution == "resolved_external"


SIGNATURE = f"public.{RULE}()"
BODY = "the census resolution guard is not installed as declared"
KEPT = "the replaced function lost or changed"
CHANGES = {
    "earlier": (EARLIER, BODY),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", BODY),
    "search path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", BODY),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", BODY),
    "setting": (f"ALTER FUNCTION {SIGNATURE} SET jit TO off", KEPT),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3713", KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", KEPT),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO other_3713", KEPT),
}


@pytest.mark.parametrize("altered", CHANGES)
def test_the_closing_check_of_0262_refuses(altered):
    """The check passes as installed, and refuses each other state."""
    statement, message = CHANGES[altered]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3713")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0262: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
