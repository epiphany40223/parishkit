"""Reading live answers through the answers-scoped selections costs no more.

The report selections come in pairs (#3903): one reads live answers only, the
other takes the answers to read, live or a Testing rehearsal's, and serves live
pages too. The planner cannot estimate a scope written as
``rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch`` and takes the
campaign's responses for one row, which once made such reads grow with the
square of the campaign's Families (#3151, #3947). So each read is measured
through both selections, over a parish's Families and over ten times as many,
by the rows its executed plans visit and the Members it looks up, never by
time.

The live-only selections stay installed until a later migration drops them;
their half of this comparison goes then, and the bound per Family stays.
"""

import json
from dataclasses import asdict, dataclass

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.jobs.broker import sql_timeout_kind
from parishkit.stewardship.reports.financial import FinancialQuery
from parishkit.stewardship.reports.ministries import MinistryQuery
from parishkit.stewardship.reports.ministry_followup import (
    FollowupQuery,
    selection_filters,
)

from ..test_financial_answers import OPTIONS
from .auth_builders import unguarded
from .plan_work import analyze_all, nested_plans, rows_visited, statement_limit
from .response_builders import activate_response_service
from .test_financial_source_postgresql import financial_source
from .test_ministry_reports_postgresql import actor
from .test_testing_review_streams_postgresql import everything

pytestmark = pytest.mark.django_db(transaction=True)

# The campaign's Ministries, 4, 9 and 1001 onwards. The same at both sizes:
# both selections of a pair compare every request with every Ministry, so more
# of them would make a sound read look quadratic.
MINISTRIES = 60
# The most rows one read may visit per Family. A Family has 4 requests and 3
# answered Members. The dearest sound reads compare its 4 requests with the 60
# Ministries twice, or its 3 standing ones once more, and a comparison that
# fails counts twice (the row, and its removal): 700 to 1,000 with the rest.
# Scanning every answered Member for each standing request visits at least
# 3 x 3 x 900 = 8,100 a Family in a parish, and ten times that in the larger.
PER_FAMILY = 2000
# How much more than the live-only selection's a read's visits may be: twice
# them, and a few rows a Family, so a tiny read is not held to a tiny number.
TIMES, SPARE = 2, 20
# The most times a read may look a Member's ParishSoft status up, per Family. It
# has 4 requests, and the menu reads them twice. These lookups are too quick for
# the plans above to show, so they are counted apart: once per request and
# Ministry, 180 a Family, they were nearly all of By Ministry's time (#3947).
LOOKUPS = 20
LOOKUP = "stewardship_member_source_status_v1"
# A read that would run for minutes is stopped, and counts as infinite.
SECONDS = 60
# auto_explain skips statements under a millisecond: the lookups a selection
# makes per request, tens of thousands of notices, which ``LOOKUPS`` bounds
# instead. One may pass that mark now and then, so counts vary by a few rows;
# the selections' own plans always do.
MEASURED = {
    "auto_explain.log_min_duration": "1",
    "statement_timeout": f"'{SECONDS}s'",
}
# A session plans its first calls of a selection for their values, and may
# then keep one plan for any: a page that calls it once per Ministry can meet
# both, so each is measured.
PLANS = {
    "first call": {},
    "kept plan": {"plan_cache_mode": "force_generic_plan"},
}

# Every Family gets three Members, an earlier response and its effective one,
# one replaced request and three standing ones over the campaign's
# Ministries, one in five of them resolved. ``sent`` is the real response and
# Member 3 the real person they are copied from.
FAMILIES = """
INSERT INTO stewardship_family_campaign
SELECT (jsonb_populate_record(f, jsonb_build_object(
    'id', md5('family' || g)::uuid, 'family_duid', 900000 + g,
    'correlation_id', gen_random_uuid(),
    'effective_submission_id', md5('new' || g)::uuid,
    'first_live_submission_id', md5('old' || g)::uuid))).*
FROM stewardship_family_campaign f, generate_series(1, %(families)s) g
WHERE f.id = %(family)s
"""
RESPONSES = """
INSERT INTO stewardship_submission
SELECT (jsonb_populate_record(s, jsonb_build_object(
    'id', md5(v.part || g)::uuid, 'family_id', md5('family' || g)::uuid,
    'baseline_id', gen_random_uuid(), 'correlation_id', gen_random_uuid(),
    'campaign_sequence', 100000 + 2 * g + v.number,
    'family_version', v.number, 'prior_submission_id', NULL,
    'answers', jsonb_set(s.answers, '{service}', jsonb_build_object(
        'proposed_members', '{}'::jsonb,
        'members', (SELECT jsonb_object_agg((1000000 + 10 * g + k)::text,
                jsonb_build_object('cannot_serve', g %% 7 = 0 AND k = 1))
            FROM generate_series(1, 3) k)))))).*
FROM stewardship_submission s, generate_series(1, %(families)s) g,
    (VALUES ('old', 1), ('new', 2)) v(part, number)
WHERE s.id = %(sent)s
"""
PEOPLE = """
INSERT INTO stewardship_source_member
SELECT (jsonb_populate_record(p, jsonb_build_object(
    'id', md5('person' || g || '-' || k)::uuid,
    'source_key', (1000000 + 10 * g + k)::text,
    'family_key', (900000 + g)::text))).*
FROM stewardship_snapshot_member m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id
JOIN stewardship_source_member p ON p.id = m.payload_id,
    generate_series(1, %(families)s) g, generate_series(1, 3) k
WHERE m.source_key = '3'
"""
ROSTERED = """
INSERT INTO stewardship_snapshot_member
SELECT (jsonb_populate_record(m, jsonb_build_object(
    'id', gen_random_uuid(), 'source_key', (1000000 + 10 * g + k)::text,
    'payload_id', md5('person' || g || '-' || k)::uuid))).*
FROM stewardship_snapshot_member m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id,
    generate_series(1, %(families)s) g, generate_series(1, 3) k
WHERE m.source_key = '3'
"""
CONTACTS = """
INSERT INTO stewardship_snapshot_contact
SELECT (jsonb_populate_record(m, jsonb_build_object(
    'id', gen_random_uuid(),
    'source_key', 'member:' || (1000000 + 10 * g + k)))).*
FROM stewardship_snapshot_contact m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id,
    generate_series(1, %(families)s) g, generate_series(1, 3) k
WHERE m.source_key = 'member:3'
"""
CATALOG = """
INSERT INTO stewardship_snapshot_ministry
SELECT (jsonb_populate_record(m, jsonb_build_object(
    'id', gen_random_uuid(), 'source_key', (1000 + i)::text))).*
FROM stewardship_snapshot_ministry m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id,
    generate_series(1, %(ministries)s - 2) i
WHERE m.source_key = '4'
"""
SELECTED = """
UPDATE stewardship_campaign_configuration
SET "values" = jsonb_set("values", '{ministry_duids}', '[4, 9]'::jsonb || (
    SELECT jsonb_agg(1000 + i) FROM generate_series(1, %(ministries)s - 2) i))
WHERE id = %(configuration)s
"""
REQUESTS = """
INSERT INTO stewardship_ministry_request
SELECT (jsonb_populate_record(r, jsonb_build_object(
    'id', md5(a.part || g || '-' || a.k)::uuid,
    'submission_id', md5(a.part || g)::uuid,
    'correlation_id', gen_random_uuid(),
    'entity_key', (1000000 + 10 * g + a.k)::text,
    'ministry_duid', CASE (3 * g + a.k) %% %(ministries)s
        WHEN 0 THEN 4 WHEN 1 THEN 9
        ELSE 999 + (3 * g + a.k) %% %(ministries)s END,
    'action', 'join',
    'state', CASE WHEN a.part = 'old' THEN 'superseded'
        WHEN (g + a.k) %% 5 = 0 THEN 'resolved' ELSE 'new' END,
    'superseded_by_id', CASE WHEN a.part = 'old'
        THEN md5('new' || g || '-' || a.k)::uuid END,
    'outcome', CASE WHEN a.part = 'new' AND (g + a.k) %% 5 = 0
        THEN 'joined' END,
    'resolved_at', CASE WHEN a.part = 'new' AND (g + a.k) %% 5 = 0
        THEN now() END))).*
FROM stewardship_ministry_request r, generate_series(1, %(families)s) g,
    (VALUES ('old', 1), ('new', 1), ('new', 2), ('new', 3)) a(part, k)
WHERE r.submission_id = %(sent)s
"""
SEEDS = (
    FAMILIES,
    RESPONSES,
    PEOPLE,
    ROSTERED,
    CONTACTS,
    CATALOG,
    SELECTED,
    REQUESTS,
)


@dataclass(frozen=True)
class Pair:
    """One report's two selections and the arguments both take around the
    answers read (``{scope}``)."""

    before: str
    scoped: str
    arguments: str

    def calls(self):
        """The calls that read live answers, the live-only selection's first."""
        live = ",'live',NULL"
        return (
            f"{self.before}({self.arguments.format(scope='')})",
            f"{self.scoped}({self.arguments.format(scope=live)})",
        )


ASKED = Pair(
    "stewardship_ministry_followup_v1",
    "stewardship_ministry_followup_v3",
    "%(campaign)s,%(filters)s::jsonb,%(staff)s,%(led)s::bigint[],"
    "gen_random_uuid(){scope},NULL,%(limit)s,0",
)
REPORT = Pair(
    "stewardship_ministry_report_v3",
    "stewardship_ministry_report_v5",
    "%(campaign)s,%(filters)s::jsonb,%(staff)s,%(led)s::bigint[]{scope},"
    "%(ministry)s,'join',NULL,0",
)
CONTACT = Pair(
    "stewardship_ministry_packet_v1",
    "stewardship_ministry_packet_v2",
    "%(campaign)s,%(chosen)s::bigint[],true,%(staff)s,%(led)s::bigint[]{scope}",
)
PLEDGE = Pair(
    "stewardship_financial_report_v1",
    "stewardship_financial_report_v2",
    "%(campaign)s,%(filters)s::jsonb{scope},%(page)s,%(size)s",
)
STAFF, LEADER = {"staff": True, "led": []}, {"staff": False, "led": [9]}
QUEUE = selection_filters(FollowupQuery())
ROSTER = selection_filters(
    FollowupQuery(state="resolved", history="all"), every_member=True
)
SUMMARY = json.dumps(MinistryQuery().selection_filters())
EVERY = json.dumps(MinistryQuery(history="all").selection_filters())
PLEDGES = json.dumps(
    {"filters": FinancialQuery(scope="historical").sql_filters(), "proof": None}
)
CHOSEN = [4, 9, *range(1001, 1001 + MINISTRIES - 2)]
MENU = "requests: the menu's counts"
READS = {
    "requests: Staff's page": (ASKED, STAFF | {"filters": QUEUE, "limit": 50}),
    "requests: a leader's page": (ASKED, LEADER | {"filters": QUEUE, "limit": 50}),
    "requests: resolved, every version": (
        ASKED,
        STAFF | {"filters": ROSTER, "limit": None},
    ),
    "report: By Ministry": (REPORT, STAFF | {"filters": SUMMARY, "ministry": None}),
    "report: one Ministry, its leader": (
        REPORT,
        LEADER | {"filters": EVERY, "ministry": 9},
    ),
    "contacts: every Ministry": (CONTACT, STAFF | {"chosen": CHOSEN}),
    "contacts: one leader": (CONTACT, LEADER | {"chosen": [9]}),
    "pledges: a page": (PLEDGE, {"filters": PLEDGES, "page": 1, "size": 50}),
    "pledges: every row": (PLEDGE, {"filters": PLEDGES, "page": None, "size": None}),
}


def visits(statement, values, plan):
    """Rows ``statement``'s executed plans visited; infinite when stopped."""
    try:
        plans = nested_plans(statement, values, MEASURED | PLANS[plan])
    except DatabaseError as error:
        if sql_timeout_kind(error) != "statement_timeout":
            raise
        return float("inf")
    return round(sum(map(rows_visited, plans)))


def lookups(statement, values):
    """How many Members ``statement`` looked up; infinite when stopped."""

    def counted(cursor):
        """The calls so far; an earlier read's can still be among them."""
        cursor.execute(
            "SELECT coalesce(sum(calls), 0) FROM pg_stat_xact_user_functions"
            " WHERE funcname=%s",
            [LOOKUP],
        )
        return int(cursor.fetchone()[0])

    def read():
        """The calls the server counts while the statement runs."""
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL track_functions = 'all'")
            before = counted(cursor)
            cursor.execute(statement, values)
            cursor.fetchall()
            return counted(cursor) - before

    found = limited(read)
    return float("inf") if found is None else found


def limited(read):
    """``read()``, or None when the time limit stopped it."""
    try:
        with statement_limit(SECONDS):
            return read()
    except AssertionError:
        return None


def menu_statement(harness, admin):
    """The menu's count of Ministry requests (None when stopped), and the
    statement and values the menu runs on every Admin page."""
    ran = []

    def record(execute, sql, params, many, context):
        """Keep the counts statement as it ran."""
        if "stewardship_ministry_followup_v" in sql:
            ran.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        counts = limited(
            lambda: admin_context._read_open_counts(
                {"ministry_report"}, admin, harness.campaign
            )
        )
    ((sql, params),) = ran
    return counts and counts[0]["ministry_report"], sql, params


def menu_before(sql):
    """The menu's statement through the live-only selection."""
    scope = (
        ", answers_mode => %(answers_mode)s,\n"
        "        answers_epoch => %(answers_epoch)s::uuid"
    )
    call = "stewardship_ministry_followup_v4("
    assert sql.count(scope) == sql.count(call) == 2
    return sql.replace(scope, "").replace(call, "stewardship_ministry_followup_v2(")


def differs(name, before, scoped, values):
    """What is wrong with ``name``'s two results over the same live answers:
    an empty string when they are equal and hold what the read is for."""

    def read():
        """Both in one statement, so both say the same observed time."""
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT o=n, o::text FROM (SELECT {before} AS o, {scoped} AS n) r",
                values,
            )
            return cursor.fetchone()

    found = limited(read)
    if found is None:
        return "stopped"
    same, document = found[0], json.loads(found[1])
    if not same:
        return "not equal"
    if not any(document.get(key) for key in ("rows", "sections", "summaries")):
        return "empty"
    if name == "contacts: one leader":
        # Some Members share their email with the leader, and some do not.
        (section,) = document["sections"]
        seen = {row["email_visibility"] for row in section["rows"]}
        return "" if seen == {"available", "not_published"} else f"only {seen}"
    return ""


@pytest.mark.parametrize("families", [900, 9000], ids=["a-parish", "ten-times"])
def test_live_answers_cost_no_more_through_the_scoped_selections(
    response_service, google, capsys, families
):
    """Over a parish's Families, and ten times as many, each selection that
    serves live pages visits neither ``PER_FAMILY`` rows a Family nor more
    than its live-only original and the margin (``TIMES``, ``SPARE``), looks
    no more than ``LOOKUPS`` Members up, and returns the same.

    The seeded tables are rewritten twice, to leave dead rows beside the live
    ones as a campaign's have: on a freshly loaded table the planner chose a
    hash join even where it otherwise scans once per row (#3151). Each count
    is printed past pytest's capture as soon as it is known, and nothing is
    judged before the last, so one run shows them all, even one cut short.
    """

    def say(text):
        """One line of the log, at once."""
        with capsys.disabled():
            print(text, flush=True)

    harness = response_service
    financial_source(
        harness,
        modules=["census", "financial", "ministry"],
        options=map(asdict, OPTIONS),
        selected=(4, 9),
    )
    harness = activate_response_service(harness)
    sent = everything(harness)
    admin = actor(harness, ("administrator",), ())
    harness.campaign.refresh_from_db()
    seeded = {
        "families": families,
        "ministries": MINISTRIES,
        "family": sent.family_id,
        "sent": sent.pk,
        "configuration": harness.campaign.active_configuration_id,
    }
    with unguarded(), connection.cursor() as cursor:
        for seed in SEEDS:
            cursor.execute(seed, seeded)
            assert cursor.rowcount > 0, seed
    for _ in range(2):
        with unguarded(), connection.cursor() as cursor:
            cursor.execute("UPDATE stewardship_submission SET mode=mode")
            cursor.execute("UPDATE stewardship_ministry_request SET state=state")
    analyze_all()

    total, sql, params = menu_statement(harness, admin)
    statements = {MENU: (menu_before(sql), sql, params)}
    for name, (pair, values) in READS.items():
        before, scoped = pair.calls()
        values = {"campaign": harness.campaign.pk} | values
        statements[name] = (f"SELECT {before}", f"SELECT {scoped}", values)

    say(f"\nRows visited a Family, {families} Families: before, now, most allowed")
    worse, stopped = [], set()
    for plan in PLANS:
        for name, (before, scoped, values) in statements.items():
            if name in stopped:
                say(f"  {name}, {plan}: not run, its first call was stopped")
                continue
            old = visits(before, values, plan) / families
            now = visits(scoped, values, plan) / families
            allowed = min(PER_FAMILY, SPARE + TIMES * old)
            verdict = "ok" if 0 < now <= allowed and old > 0 else "WORSE"
            line = f"{name}, {plan}: {old:.0f}, {now:.0f}, {allowed:.0f} {verdict}"
            say(f"  {line}")
            if verdict != "ok":
                worse.append(line)
            if float("inf") in (old, now):
                stopped.add(name)
    for name, (_, scoped, values) in statements.items():
        looked = lookups(scoped, values) / families
        line = f"{name}, Members looked up: {looked:.1f}, {LOOKUPS} allowed"
        say(f"  {line}")
        # These two look every Member up, so counting none means that the
        # function was renamed or inlined, and the bound no longer sees it.
        every = name in ("report: By Ministry", "contacts: every Ministry")
        if looked > LOOKUPS or (every and looked < 1):
            worse.append(line)
    wrong = {}
    if families < 1000:
        for name, (pair, values) in READS.items():
            values = {"campaign": harness.campaign.pk} | values
            if why := differs(name, *pair.calls(), values):
                wrong[name] = why
        say(f"  results that differ: {wrong or 'none'}")
    # Every standing seeded request to review, and the real response's own.
    expected = 1 + sum(
        (family + member) % 5 != 0
        for family in range(1, families + 1)
        for member in (1, 2, 3)
    )
    say(f"  the menu's count: {total}, expected {expected}")
    assert (worse, wrong, total) == ([], {}, expected)
