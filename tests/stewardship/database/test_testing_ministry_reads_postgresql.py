"""Frozen migration 0233: the answers-scoped Ministry selections (#3151).

0233 adds scoped twins of the follow-up selection, the Ministry report
selection and the follow-up packet, each a copy of its newest definition
(0198) that reads one answers scope where its original reads live answers
only. Ministry requests reads them while the site is in Testing mode
(``test_testing_ministry_postgresql.py``). Given live answers, each twin
returns exactly its original's result, read through the restricted web login,
at every point of a campaign's life; which of them live pages read through,
and what that costs, is ``test_live_read_work_postgresql.py``'s. 0233's
closing check passes on the installed schema and refuses a twin that still
reads live answers only, one that shares an unpublished contact detail on a
Testing request, one made SECURITY DEFINER, one with other grants and a
missing one, each in a transaction that is rolled back.
"""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministries import DETAIL_SORTING, MinistryQuery
from parishkit.stewardship.reports.ministry_followup import (
    NOT_IN_SOURCE,
    FollowupQuery,
    selection_filters,
)
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import member
from .auth_builders import unguarded
from .earlier_guards import put_back_0250
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    ministry_source,
    respond,
    revisit,
    start,
)
from .source_builders import promote
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_ministry_reports_postgresql import actor, prepare, setup
from .test_ministry_review_postgresql import decide

pytestmark = pytest.mark.django_db(transaction=True)

# Member 3's email, which ParishSoft does not publish.
EMAIL = "valid@example.org"


def test_the_scoped_twins_read_live_answers_as_their_originals(response_service):
    """The scoped selections (0233) given live answers return their live-only
    originals' result, in one statement so the observed time agrees: the
    copies change only the scope."""
    harness = setup(response_service)
    campaign_id = harness.campaign.pk
    staff = actor(harness, ("staff",), ())
    # Food pantry's leader, who sees the Member's unpublished email on the
    # live request: the copies share it on a live one only.
    pantry = actor(harness, ("ministry_leader",), (9,))
    # Every request, every version, any Member presence; and the report's
    # whole history.
    followup = selection_filters(
        FollowupQuery(state="any", history="all"), every_member=True
    )
    report = json.dumps(MinistryQuery(history="all", state="any").selection_filters())

    def pair(sql, filters=followup, reader=staff):
        """Both results of one statement, decoded."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql, {"c": campaign_id, "f": filters, "a": reader.identity})
            old, new = cursor.fetchone()
        return json.loads(old), json.loads(new)

    old, new = pair(
        "SELECT stewardship_ministry_followup_v2(%(c)s,%(f)s::jsonb,%(a)s)::text,"
        "stewardship_ministry_followup_v4(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL)::text"
    )
    assert old == new and old["rows"]
    for action in ("join", "leave"):
        old, new = pair(
            "SELECT stewardship_ministry_report_v4(%(c)s,%(f)s::jsonb,%(a)s,"
            f"9,'{action}')::text,"
            "stewardship_ministry_report_v6(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL,"
            f"9,'{action}')::text",
            report,
        )
        assert old == new and old["summaries"]
    old, new = pair(
        "SELECT stewardship_ministry_report_v4(%(c)s,%(f)s::jsonb,%(a)s,"
        "9,'join')::text,"
        "stewardship_ministry_report_v6(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL,"
        "9,'join')::text",
        report,
        pantry,
    )
    assert old == new and EMAIL in json.dumps(old["rows"])
    old, new = pair(
        "SELECT stewardship_ministry_packet_v1(%(c)s,NULL,true,false,"
        "ARRAY[4,9]::bigint[])::text,"
        "stewardship_ministry_packet_v2(%(c)s,NULL,true,false,"
        "ARRAY[4,9]::bigint[],'live',NULL)::text"
    )
    assert old == new and EMAIL in json.dumps(old["sections"])
    old, new = pair(
        "SELECT stewardship_ministry_packet_v1(%(c)s,ARRAY[4,9]::bigint[],true,true,"
        "'{}'::bigint[])::text,"
        "stewardship_ministry_packet_v2(%(c)s,ARRAY[4,9]::bigint[],true,true,"
        "'{}'::bigint[],'live',NULL)::text"
    )
    assert old == new and old["sections"]
    # The scoped twins given another scope read none of the live requests.
    _old, new = pair(
        "SELECT stewardship_ministry_followup_v2(%(c)s,%(f)s::jsonb,%(a)s)::text,"
        "stewardship_ministry_followup_v4(%(c)s,%(f)s::jsonb,%(a)s,'test',"
        "gen_random_uuid())::text"
    )
    assert new["rows"] == []


# Every reader: Staff, a leader of one Ministry each way, of both, and of none.
READERS = ((True, []), (False, [9]), (False, [4]), (False, [4, 9]), (False, []))
# The selections' calls, with the answers read where ``{scope}`` is.
FOLLOWUP = (
    "stewardship_ministry_followup_{version}(%(c)s,%(f)s::jsonb,%(staff)s,"
    "%(led)s::bigint[],%(viewer)s::uuid{scope},%(request)s::uuid,%(limit)s,%(skip)s)"
)
REPORT = (
    "stewardship_ministry_report_{version}(%(c)s,%(f)s::jsonb,%(staff)s,"
    "%(led)s::bigint[]{scope},%(ministry)s,%(action)s,%(limit)s,%(skip)s)"
)
PACKET = (
    "stewardship_ministry_packet_{version}(%(c)s,%(chosen)s::bigint[],"
    "%(history)s,%(staff)s,%(led)s::bigint[]{scope})"
)
# Every row, and the second row alone.
WHOLE, SECOND = {"limit": None, "skip": 0}, {"limit": 1, "skip": 1}


def reads(request):
    """Each read of the three selections: its name, call, versions and values.

    ``request`` is a request's id, for the follow-up page's read of one.
    """
    whole = {"state": "any", "history": "all"}

    def queue(fields, page=WHOLE, one=None, every=False):
        """One read of the follow-up selection."""
        filters = selection_filters(FollowupQuery(**fields), every_member=every)
        values = {"f": filters, "request": one} | page
        return "requests", FOLLOWUP, ("v1", "v3"), values

    def report(fields, ministry=None, action="join", page=WHOLE):
        """One read of the Ministry report selection."""
        filters = json.dumps(MinistryQuery(**fields).selection_filters())
        values = {"f": filters, "ministry": ministry, "action": action} | page
        return "report", REPORT, ("v3", "v5"), values

    yield queue({}, SECOND)
    yield queue(whole, SECOND)
    yield queue({}, one=request)
    yield queue(whole, every=True)
    for fields in (
        {},
        whole,
        *({"sort": sort} | whole for sort in ("name", "ministry", "oldest")),
        {"search": "food"} | whole,
        {"search": "example"} | whole,
        {"ministry": "9"} | whole,
        {"action": "leave"} | whole,
        {"state": "resolved", "outcome": "joined"},
        {"state": NOT_IN_SOURCE},
    ):
        yield queue(fields)
    yield report({}, page=SECOND)
    for fields in (
        *({"sort": sort} for sort in ("name", "name_desc", "duid", "duid_desc")),
        {"search": "food"},
    ):
        yield report(fields)
    # Every filter and order of one Ministry's requests, a day that has begun
    # in one zone and not in the other included, then the other Ministries.
    for fields in (
        {},
        {"state": "unresolved"},
        {"search": "example"},
        *({"sort": sort} | whole for sort in DETAIL_SORTING.tokens),
        *(
            {"start": day, "end": day, "zone": zone} | whole
            for day in ("2000-01-01", datetime.now(UTC).date().isoformat())
            for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
        ),
    ):
        yield report(fields, 9)
    yield report(whole, 9, page=SECOND)
    for ministry, action in ((9, "leave"), (4, "join"), (4, "leave"), (77, "join")):
        yield report(whole, ministry, action)
    for chosen in (None, [9]):
        for history in (False, True):
            values = {"chosen": chosen, "history": history}
            yield "contacts", PACKET, ("v1", "v2"), values


def compared(harness, request=None):
    """Every read of live answers, through both versions at once, for every
    reader: they are equal, and each selection's results, without the time
    they were read, are returned in order."""
    results = {}
    with connection.cursor() as cursor:
        for name, call, (old, new), values in reads(request or uuid4()):
            before = call.format(version=old, scope="")
            now = call.format(version=new, scope=",'live',NULL")
            for staff, led in READERS:
                given = {"c": harness.campaign.pk, "viewer": uuid4()}
                given |= {"staff": staff, "led": led} | values
                cursor.execute(f"SELECT {before}::text,{now}::text", given)
                before_text, now_text = cursor.fetchone()
                assert before_text == now_text, (name, given)
                document = json.loads(now_text)
                document["metadata"].pop("observed_at")
                results.setdefault(name, []).append(document)
    return results


def listed(results, name):
    """How many rows the reads of ``name`` returned in all."""
    return sum(
        len(document.get("rows", ()))
        + sum(len(section["rows"]) for section in document.get("sections", ()))
        for document in results[name]
    )


def shares(harness, ministry):
    """Whose email ``ministry``'s leader sees: each request's kind of Member
    with its email's visibility."""
    call = PACKET.format(version="v2", scope=",'live',NULL")
    values = {"c": harness.campaign.pk, "staff": False, "led": [ministry]}
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {call}::text", values | {"chosen": None, "history": True}
        )
        (section,) = json.loads(cursor.fetchone()[0])["sections"]
    return {(row["entity_kind"], row["email_visibility"]) for row in section["rows"]}


# Every live response and request copied into a rehearsal, as Testing answers
# that wait for their deletion beside live ones.
REHEARSED = (
    """
    INSERT INTO stewardship_submission
    SELECT (jsonb_populate_record(s, jsonb_build_object(
        'id', md5('test' || s.id)::uuid, 'mode', 'test',
        'rehearsal_epoch_id', %(epoch)s, 'baseline_id', gen_random_uuid(),
        'prior_submission_id', NULL))).*
    FROM stewardship_submission s WHERE s.mode = 'live'
    """,
    """
    INSERT INTO stewardship_ministry_request
    SELECT (jsonb_populate_record(r, jsonb_build_object(
        'id', md5('test' || r.id)::uuid,
        'submission_id', md5('test' || r.submission_id)::uuid,
        'superseded_by_id', CASE WHEN r.superseded_by_id IS NOT NULL
            THEN md5('test' || r.superseded_by_id)::uuid END))).*
    FROM stewardship_ministry_request r
    """,
)


def test_live_ministry_reads_agree_through_a_campaigns_life(response_service):
    """Every filter, order and page of the three selections, for Staff and
    each kind of leader, is the same through both versions at every point of a
    campaign: before any answer, answered, withdrawn and edited, with a Member
    who cannot serve and is linked to one the Family added, beside Testing
    answers, for a Member no longer in ParishSoft, and archived."""
    harness = response_service
    start(harness)
    snapshot, claim = prepare(ministry_source())
    promote(snapshot, claim, harness.campaign, harness.rings)
    harness = activate_response_service(harness)
    empty = compared(harness)
    assert not any(listed(empty, name) for name in empty)

    added = str(uuid4())
    form = load_form(harness)
    answers = answers_for(form)
    answers["proposed_members"][added] = member(first_name="New", last_name="Person")
    answers["ministries"]["proposed_members"][added] = {"join": [9]}
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": [4]}
    respond(harness, form, answers)
    answered = compared(harness, MinistryRequest.objects.first().pk)
    assert all(listed(answered, name) for name in answered)
    assert EMAIL in json.dumps(answered)

    # The leave is withdrawn, and Staff edit the join into Ministry 4.
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
    respond(harness, form, answers)
    assert MinistryRequest.objects.filter(state="cancelled").exists()
    join = MinistryRequest.objects.exclude(state__in=["superseded", "cancelled"]).get(
        entity_kind="member"
    )
    decide(
        harness,
        actor(harness, ("staff",), ()),
        "edit",
        join,
        fields={"value": ["4"]},
    )
    assert join.reviewed_ministry_duid == 4
    edited = compared(harness, join.pk)
    assert edited != answered
    # The edited join shares the Member's email with Ministry 4's leaders; the
    # withdrawn leave beside it does not.
    assert shares(harness, 4) == {("member", "available"), ("member", "not_published")}
    assert shares(harness, 9) == {("proposed_member", "available")}

    # Member 3 cannot serve, in the Family's latest response alone, so their
    # unpublished email is withheld again; then they turn out to be the person
    # the Family added, whose email is withheld too.
    latest = Submission.objects.order_by("-family_version").first()
    service = {
        "members": {"3": {"cannot_serve": True}},
        "proposed_members": {added: {"cannot_serve": False}},
    }
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_submission SET answers="
            "jsonb_set(answers,'{service}',%s::jsonb) WHERE id=%s",
            [json.dumps(service), latest.pk],
        )
    unable = compared(harness, join.pk)
    assert unable != edited
    assert shares(harness, 4) == {("member", "not_published")}
    assert shares(harness, 9) == {("proposed_member", "available")}
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stewardship_added_member_link (id,correlation_id,"
            "family_id,proposed_key,member_key,proposal_id,snapshot_id) VALUES "
            "(gen_random_uuid(),gen_random_uuid(),%s,%s,'3',gen_random_uuid(),%s)",
            [latest.family_id, added, snapshot.pk],
        )
    linked = compared(harness, join.pk)
    assert linked != unable
    assert shares(harness, 9) == {("proposed_member", "not_published")}

    # Testing answers beside the live ones change no live read.
    epoch = uuid4()
    with unguarded(), connection.cursor() as cursor:
        for statement in REHEARSED:
            cursor.execute(statement, {"epoch": epoch})
            assert cursor.rowcount > 0
    assert compared(harness, join.pk) == linked
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT jsonb_array_length(stewardship_ministry_followup_v3("
            "%s,%s::jsonb,true,'{}',gen_random_uuid(),'test',%s)->'rows')",
            [
                harness.campaign.pk,
                selection_filters(FollowupQuery(state="any", history="all")),
                epoch,
            ],
        )
        assert cursor.fetchone()[0] > 0

    # Archived, the campaign reads its own source once there is no current one.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_campaign_credentials SET source_snapshot_id=%s "
            "WHERE campaign_id=%s",
            [snapshot.pk, harness.campaign.pk],
        )
        assert cursor.rowcount == 1
        cursor.execute("UPDATE stewardship_campaign SET state='archived'")
        cursor.execute(
            "UPDATE stewardship_source_current "
            "SET generation=0,organization_id=NULL,snapshot_id=NULL"
        )
    assert compared(harness, join.pk) == linked

    # Member 3 is gone from ParishSoft: only Staff's readers still list them.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM stewardship_snapshot_member "
            "WHERE snapshot_id=%s AND source_key='3'",
            [snapshot.pk],
        )
        assert cursor.rowcount == 1
    gone = compared(harness, join.pk)
    assert gone != linked and listed(gone, "requests")


MIGRATION = (SCHEMA_FILES / "migrations/0233_testing_ministry_reads.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]


def twin(name):
    """0233's own definition of ``name``, as CREATE OR REPLACE."""
    body = MIGRATION[MIGRATION.index(f"CREATE FUNCTION public.{name}(") :]
    return body[: body.index("\n$$;\n") + len("\n$$;\n")].replace(
        "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"
    )


def check_refuses(statement, message):
    """Run ``statement`` and then 0233's closing check, which must refuse it."""
    with (
        pytest.raises(DatabaseError, match=f"Migration 0233 {message}"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        put_back_0250(cursor)
        cursor.execute(statement)
        cursor.execute(CHECK)


def test_migration_0233_check_passes_and_refuses_broken_twins():
    """0233's closing check passes on its own schema (with what 0250, #3307,
    changed since put back) and refuses a twin
    that still reads live answers only (0198's own body), one that takes a
    Testing request as consent or shows its unpublished address, one made
    SECURITY DEFINER, one with other grants, and a missing one."""
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0250(cursor)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    installed = "did not install"
    # The twin with the scope taken out again: 0198's live-only reads.
    live_only = twin("stewardship_ministry_followup_v3").replace(
        "mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch",
        "mode='live'",
    )
    assert live_only.count("mode='live'") == 2
    check_refuses(live_only, "\\(Testing Ministry requests\\) did not scope")
    # Each rule that keeps unpublished details from a leader in Testing.
    consent = "AND answers_mode='live'\n"
    for name, rule in (
        ("stewardship_ministry_report_v5", consent),
        ("stewardship_ministry_packet_v2", consent),
        ("stewardship_ministry_report_v5", " OR answers_mode='live'"),
    ):
        changed = twin(name)
        assert changed.count(rule) == 1
        check_refuses(
            changed.replace(rule, "\n" if rule == consent else " OR true"),
            "\\(Testing Ministry requests\\) did not scope",
        )
    check_refuses(
        "ALTER FUNCTION public.stewardship_ministry_report_v5("
        "uuid,jsonb,boolean,bigint[],text,uuid,integer,text,integer,integer) "
        "SECURITY DEFINER",
        f"\\(Testing Ministry requests\\) {installed}",
    )
    check_refuses(
        "REVOKE EXECUTE ON FUNCTION public.stewardship_ministry_followup_v4("
        "uuid,jsonb,uuid,text,uuid,uuid,integer,integer) FROM PUBLIC",
        f"\\(Testing Ministry requests\\) {installed}",
    )
    check_refuses(
        "DROP FUNCTION public.stewardship_ministry_packet_v2("
        "uuid,bigint[],boolean,boolean,bigint[],text,uuid)",
        f"\\(Testing Ministry requests\\) {installed}",
    )
