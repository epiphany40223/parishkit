"""A Family's name lists its heads in household order, in SQL as in Python (#3300).

``parishsoft.household_order`` is the one rule and
``stewardship_household_order_v1`` (frozen migration 0246) its one SQL twin.
These tests hold the two together over generated Members, hold every
selection that builds a name to it, and fail when another installed function
orders heads or Members by itself.
"""

import itertools
import json
import random
import re
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.parishsoft import household_order
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.directories import DirectoryQuery
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.export_tasks import load_document
from parishkit.stewardship.reports.financial import FinancialQuery
from parishkit.stewardship.reports.financial_exports import create_financial_export
from parishkit.stewardship.reports.information import (
    InformationQuery,
    information_page,
)
from parishkit.stewardship.reports.information_exports import create_information_export
from parishkit.stewardship.source.household import entity_order, member_types
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import snapshot_family_names

from ..household_order_scan import listed_types, sql_orders
from ..test_financial_answers import OPTIONS
from .earlier_guards import definition_before
from .family_name_cases import BASE, DEFAULT, member, seed_name_cases
from .response_builders import activate_response_service, answers_for, load_form
from .response_builders import respond as answer
from .role_grants import web_login
from .task_logins import task_login
from .test_directories_postgresql import page as directory
from .test_family_name_functions_postgresql import sql_names
from .test_family_name_sql_postgresql import sql_family_names
from .test_financial_report_postgresql import family_session, head, report
from .test_financial_source_postgresql import financial_source
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

RULE = "stewardship_household_order_v1"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0246_household_order_names.sql"
)
# The selections of a Family's name that 0246 replaces; never a later one's.
SELECTIONS = (
    "stewardship_family_display_name_v1",
    "stewardship_directory_report_v1",
    "stewardship_directory_report_v2",
    "stewardship_financial_report_v1",
    "stewardship_financial_report_v2",
    "stewardship_information_report_v1",
    "stewardship_information_report_v3",
)

ABSENT = object()
# Every type the rule knows, others ParishSoft has, spellings it does not
# know, and values that are no text.
TYPES = (
    *("Head", "Husband", "Wife", "Child", "Son", "Daughter"),
    *("Adult", "Young Adult", "Other", "Grandparent", "", " "),
    *("head", "WIFE", "Wife ", "child", "Ärzt"),
    *(None, ABSENT, 7, True, ["Head"], {"Head": 1}),
)
# Earlier, later and equal dates, text that is no date (accents sort after
# every letter by code point, unlike in a language's collation), and values
# that are missing or no text.
BIRTHS = (
    *("2001-02-03", "2001-02-03", "1999-12-31", "2010-01-01", "2001-2-3"),
    *("unknown", "Unknown", "élan", "zoo", " ", ""),
    *(None, ABSENT, 20010203, False, ["2001-02-03"]),
)


def people():
    """Two Members of each type and birth date, with DUIDs of 1 to 12 digits."""
    chance = random.Random(3300)
    pairs = [pair for pair in itertools.product(TYPES, BIRTHS) for _ in range(2)]
    duids = set(range(1, 12))
    while len(duids) < len(pairs):
        duids.add(chance.randrange(1, 10 ** chance.randrange(2, 13)))
    duids = sorted(duids)
    chance.shuffle(duids)
    return [
        {"memberDUID": duid}
        | {
            key: value
            for key, value in (("memberType", kind), ("birthdate", born))
            if value is not ABSENT
        }
        for duid, (kind, born) in zip(duids, pairs, strict=True)
    ]


def test_sql_orders_members_exactly_as_python_does():
    """Over every combination, and whatever order the Members come in."""
    members = people()
    expected = [each["memberDUID"] for each in sorted(members, key=household_order)]
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT array_agg(d ORDER BY {RULE}(m, d)), count(DISTINCT {RULE}(m, d)) "
            "FROM jsonb_array_elements(%s::jsonb) m "
            "CROSS JOIN LATERAL (SELECT (m->>'memberDUID')::bigint) x(d)",
            [json.dumps(members)],
        )
        found, keys = cursor.fetchone()
    assert len(members) == 2 * len(TYPES) * len(BIRTHS)
    # No two Members share a key, so no order is left to chance.
    assert found == expected and keys == len(members)
    # The groups the rule names, in turn: heads, other adults, children.
    kinds = {each["memberDUID"]: each.get("memberType") for each in members}
    groups = [
        0
        if kinds[duid] in ("Head", "Husband", "Wife")
        else 2
        if kinds[duid] in ("Child", "Son", "Daughter")
        else 1
        for duid in found
    ]
    assert groups == sorted(groups) and set(groups) == {0, 1, 2}


def test_every_name_lists_generated_heads_in_one_order(response_service):
    """The two SQL names and Python's agree for heads of every pair of types,
    with the lower DUID first and last, sharing a surname or not."""
    snapshot = SourceCurrent.objects.get().snapshot_id
    cases = []
    for number, (one, two, last) in enumerate(
        itertools.product(TYPES, TYPES, ("Lee", "Fox"))
    ):
        start = BASE + 100_000 + number * 10
        heads = {
            start + 2: member("Ann", "Lee") | {"birthdate": "2001-01-01"},
            start + 1: member("Bo", last) | {"birthdate": "1999-01-01"},
        }
        for values, kind in zip(heads.values(), (one, two), strict=True):
            if kind is not ABSENT:
                values["memberType"] = kind
        cases.append((f"generated {number}", {"lastName": "Lee"}, heads, None))
    duids = seed_name_cases(snapshot, cases, first=BASE + 50_000)
    python = snapshot_family_names(snapshot, list(duids), DEFAULT)
    assert sql_names(snapshot, duids, DEFAULT) == python
    assert sql_family_names(snapshot, duids, DEFAULT) == python
    assert {"Lee, Ann and Bo", "Lee, Bo and Ann", "Lee / Fox, Ann / Bo"} == set(
        python.values()
    )


def test_a_list_places_members_as_the_name_does(response_service):
    """entity_order, given what member_types reads from the snapshot, is the
    same order, so a page names a Family as it lists the Family's Members."""
    snapshot = SourceCurrent.objects.get().snapshot_id
    heads = {
        BASE + 301: member("Wanda", "Lee", "Wife"),
        BASE + 302: member("Cy", "Lee", "Son") | {"birthdate": "2012-01-01"},
        BASE + 303: member("Di", "Lee", "Daughter") | {"birthdate": "2009-01-01"},
        BASE + 304: member("Al", "Lee", "Adult"),
        BASE + 305: member("Hal", "Lee", "Husband"),
    }
    name = "Lee, Hal, Wanda, Al, Di and Cy"
    (duid,) = seed_name_cases(snapshot, (("", {"lastName": "Lee"}, heads, name),))
    types = member_types(snapshot, heads)
    listed = sorted(
        heads, key=lambda key: entity_order("member", str(key), *types[str(key)])
    )
    assert [heads[key]["firstName"] for key in listed] == [
        "Hal",
        "Wanda",
        "Al",
        "Di",
        "Cy",
    ]
    assert snapshot_family_names(snapshot, [duid]) == {duid: name}


# Why an installed function may still order Members or heads by itself, by its
# name without the version: a next version of it may as well.
_PERSON = "picks or lists people by name across Families, not one Family's Members"
EXCEPTIONS = {
    "stewardship_delivery_page_member_names": _PERSON,
    "stewardship_member_names_for": _PERSON,
    "stewardship_member_names": _PERSON,
    "stewardship_leaders_without_user": _PERSON,
    "stewardship_ministry_leader_list": _PERSON,
}


def test_no_installed_sql_orders_members_by_a_rule_of_its_own():
    """Only the shared rule lists the types, and every other function that
    sorts Members or heads uses it or is a listed exception."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.proname, p.prosrc FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' "
            "UNION ALL SELECT viewname, definition FROM pg_views "
            "WHERE schemaname='public'"
        )
        sources = cursor.fetchall()
    assert len(sources) > 500
    assert {name for name, text in sources if len(listed_types(text)) > 1} == {RULE}
    ordering = {
        re.sub(r"_v\d+$", "", name): found
        for name, text in sources
        if (found := sql_orders(text))
    }
    assert ordering.keys() == EXCEPTIONS.keys(), ordering
    # The same scan finds the order each selection had of its own before 0246.
    assert all(sql_orders(definition_before("0246", name)) for name in SELECTIONS)
    # Each selection of a name still installed gets its order from the rule,
    # itself or through a newer function it calls.
    users = {name for name, text in sources if f"{RULE}(" in text}
    for name, text in sources:
        if name in SELECTIONS:
            assert name in users or any(f"{user}(" in text for user in users), name


def two_families(harness):
    """Two "Same" Families whose names sort one way by household order and the
    other way by Member DUID, each with a pledge and a request."""
    people = {
        21: head(21, 2) | dict(firstName="Amy", lastName="Same", memberType="Wife"),
        31: head(31, 2) | dict(firstName="Zed", lastName="Same", memberType="Husband"),
        22: head(22, 6) | dict(firstName="Nan", lastName="Same", memberType="Wife"),
        32: head(32, 6) | dict(firstName="Max", lastName="Same", memberType="Head"),
    }
    for values in people.values():
        values["emailAddress"] = f"m{values['memberDUID']}@example.org"
    financial_source(
        harness,
        options=map(asdict, OPTIONS),
        extra_families={
            duid: dict(familyDUID=duid, registeredOrganizationID=5, lastName="Same")
            for duid in (2, 6)
        },
        extra_members=people,
    )
    harness = activate_response_service(harness)
    with web_login():
        for duid in (2, 6):
            family = family_session(harness, duid)
            form = load_form(family)
            answers = answers_for(form) | {"additional_information": "Please call"}
            answers["financial"] = dict(annual_pledge="0", frequency="", shares={})
            answer(family, form, answers)
    return harness


HOUSEHOLD = [(6, "Same, Max and Nan"), (2, "Same, Zed and Amy")]
BY_DUID = [(2, "Same, Amy and Zed"), (6, "Same, Nan and Max")]


def named(rows, name="family_name"):
    """The (DUID, name) of the two Families among ``rows``, in row order."""
    return [(row["family_duid"], row[name]) for row in rows if row["family_duid"] != 1]


def information(harness, **values):
    """The Additional information page's rows, read as the web role."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        query = InformationQuery.parse(values)
        return information_page(harness.campaign.pk, query)["rows"]


def test_pages_sort_search_and_show_the_same_name(response_service):
    """The directory, Financial stewardship and Additional information: what
    SQL sorts and searches by is what the page shows, both ways and paged."""
    harness = two_families(response_service)
    reads = (
        lambda **values: named(directory(harness, **values)["rows"], "display_name"),
        lambda **values: named(report(harness, **values)["rows"]),
        lambda **values: named(information(harness, **values)),
    )
    for read in reads:
        assert read(sort="name") == HOUSEHOLD
        assert read(sort="name_desc") == HOUSEHOLD[::-1]
        assert read(search="zed and amy") == [HOUSEHOLD[1]]
        # The directory finds each word by itself (#4045); the others, the run.
        found = [HOUSEHOLD[1]] if read is reads[0] else []
        assert read(search="amy and zed") == found
    # One Family a page: the same order, no Family twice or missed.
    paged = [
        named(report(harness, sort="name", page_size=1, page=str(number))["rows"])
        for number in (1, 2)
    ]
    assert paged[0] + paged[1] == HOUSEHOLD


def capture_all(harness):
    """Ask for one export of each report, sorted by name; returns their ids."""
    actor = user("admin@example.org").pk
    shared = dict(campaign_id=harness.campaign.pk, format="csv", browser_timezone="UTC")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        store = harness.service.store
        return [
            create_directory_export(
                store,
                actor,
                query=DirectoryQuery(),
                postal=False,
                mac=harness.rings.mac,
                request_key=uuid4(),
                **shared,
            ).pk,
            create_financial_export(
                store,
                actor,
                query=FinancialQuery(sort="name", scope="historical"),
                request_key=uuid4(),
                **shared,
            ).pk,
            create_information_export(
                store,
                actor,
                query=InformationQuery(sort="name"),
                history=False,
                request_key=uuid4(),
                **shared,
            ).pk,
        ]


def rendered(harness, request_id):
    """The (DUID, name) rows of one file, as the render task loads it."""
    with work_transaction():
        request = ExportRequest.objects.get(pk=request_id)
        document = load_document(request, general=harness.rings.general)
    name = document.headings.index("Family")
    duid = document.headings.index("Family DUID")
    return [(int(row[duid]), row[name]) for row in document.rows if int(row[duid]) != 1]


def replacements():
    """0246's own CREATE OR REPLACE statements, by function name."""
    text = FROZEN.read_text(encoding="utf-8")
    found = re.findall(
        r"^(CREATE OR REPLACE FUNCTION public\.(\w+)\(.*?(\$\$).*?\$\$;)",
        text,
        re.M | re.S,
    )
    assert {name for _, name, _ in found} == set(SELECTIONS)
    return {name: statement for statement, name, _ in found}


@contextmanager
def before_0246():
    """The selections as the previous release installed them, then today's again."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname='public' AND p.proname=ANY(%s)",
            [list(SELECTIONS)],
        )
        installed = dict(cursor.fetchall())
        for name in installed:
            cursor.execute(definition_before("0246", name))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            for definition in installed.values():
                cursor.execute(definition)


def test_a_file_captured_before_the_change_renders_as_it_was_captured(
    response_service,
):
    """An export asked for before the upgrade and rendered (or retried) after
    it keeps its names and their order; one asked for since has the new ones.
    The capture itself is never touched."""
    harness = two_families(response_service)
    with before_0246():
        old = capture_all(harness)
    new = capture_all(harness)
    for before, after in zip(old, new, strict=True):
        assert rendered(harness, before) == BY_DUID
        assert rendered(harness, before) == BY_DUID
        assert rendered(harness, after) == HOUSEHOLD


class Rollback(Exception):
    """Undoes a transaction.atomic() block that passed."""


@pytest.mark.usefixtures("before_0276")
def test_0246_check_refuses_a_missing_rule_and_each_older_selection():
    """Its DO block passes on what it installed, and refuses to commit while
    any selection is the earlier one, the rule differs or a grant changed."""
    text = FROZEN.read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?;$", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    rule = re.search(rf"^CREATE FUNCTION public\.{RULE}\(.*?\$\$;", text, re.M | re.S)[
        0
    ].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    wrong = {
        f"ALTER FUNCTION {RULE}(jsonb,bigint) SECURITY DEFINER": "not installed as",
        rule.replace('"Husband"', '"HUSBAND"'): "does not give household order",
        rule.replace("'\\x0201'", "'\\x0100'"): "does not give household order",
        "REVOKE ALL ON FUNCTION stewardship_family_display_name_v1(uuid,bigint,text)"
        " FROM PUBLIC": "lost or changed",
        **{
            definition_before("0246", name): f"not in household order: {name}"
            for name in SELECTIONS
        },
    }
    # As an upgrade runs it: over the earlier selections. Undone at the end, so
    # a later migration's versions of them are neither judged nor lost.
    with (
        connection.cursor() as cursor,
        pytest.raises(Rollback),
        transaction.atomic(),
    ):
        cursor.execute(acl)
        for name in SELECTIONS:
            cursor.execute(definition_before("0246", name))
        for statement in replacements().values():
            cursor.execute(statement)
        cursor.execute(check)
        for statement, message in wrong.items():
            assert statement != rule
            with (
                pytest.raises(DatabaseError, match=f"Migration 0246: .*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(statement)
                cursor.execute(check)
        raise Rollback
