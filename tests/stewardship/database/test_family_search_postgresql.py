"""A Family is found by any of its words (#4045, frozen migration 0286).

The directory selection is the one place that searches Families, so these cases
ask it, as it is and as it was, about the same synthetic Families. What the page
and Find a Family do with its rows is in ``test_directories_postgresql.py``.
"""

import json
import random
import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.directories import DirectoryQuery, find_families
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.export_models import DirectoryExportSnapshot
from parishkit.stewardship.reports.migrations import __path__ as migrations_path

from .earlier_guards import definition_before
from .response_builders import response_source
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_directories_postgresql import page
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

REPORT = "stewardship_directory_report_v2"
READER = "stewardship_family_search_v1"
FROZEN = (
    Path(migrations_path[0]).parents[1]
    / "schema/migrations/0286_family_search_words.sql"
)
FILTERS = {"reason": "any", "phone": "any", "response": "any", "sort": "duid"}


def add_family(data, duid, last, heads, *, address=None, phones=None, **fields):
    """One listed Family; each head is a first name or a Member's own fields."""
    data.families[duid] = {
        "familyDUID": duid,
        "familyID": duid + 100000,
        "registeredOrganizationID": 5,
        "famGroupID": 7,
        "lastName": last,
        "firstName": "",
        **dict(
            zip(
                ("primaryAddress1", "primaryCity", "primaryState", "primaryPostalCode"),
                address or (),
                strict=False,
            )
        ),
        **(phones or {}),
        **fields,
    }
    for index, head in enumerate(heads):
        own = {"firstName": head} if isinstance(head, str) else head
        member = duid * 1000 + index
        data.members[member] = {
            "memberDUID": member,
            "familyDUID": duid,
            "lastName": last,
            "memberType": "Head" if index == 0 else "Wife",
            "memberStatus": "Active",
            "emailAddress": "",
            **own,
        }


def load(harness, data):
    """Promote ``data`` as the campaign's current ParishSoft data."""
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)


def listed(cursor, campaign, text, function, sort):
    """The DUIDs of the Families that ``function`` finds for ``text``, in order."""
    parameters = {
        "filters": FILTERS | {"search": text, "sort": sort},
        "postal": False,
        "exact": False,
        "family_id": None,
    }
    cursor.execute(
        f"SELECT {function}(%s,%s::jsonb)::text", [campaign.pk, json.dumps(parameters)]
    )
    return [row["family_duid"] for row in json.loads(cursor.fetchone()[0])["rows"]]


def found(cursor, campaign, text, function=REPORT):
    """The DUIDs of every Family that ``function`` finds for ``text``."""
    return set(listed(cursor, campaign, text, function, "duid"))


def likely(cursor, campaign, text, function=REPORT):
    """The same in Find a Family's order, the likely Family first."""
    return listed(cursor, campaign, text, function, "likely")


def earlier(cursor):
    """Install the selection as it was before 0286 beside today's; its name."""
    assert connection.in_atomic_block, "the caller rolls this back"
    name = f"{REPORT}_before"
    cursor.execute(definition_before("0286", REPORT).replace(REPORT, name))
    return name


def before_0303(cursor):
    """Install the selection and its reader as they were before 0303 (#4379) beside
    today's; the selection's name. The caller rolls this back, or drops the two."""
    name = f"{REPORT}_before_0303"
    for function in (READER, REPORT):
        cursor.execute(
            definition_before("0303", function)
            .replace(READER, f"{READER}_before_0303")
            .replace(REPORT, name)
        )
    return name


OBRIEN, OTHER, NUNEZ, LANE, SMITH, NORDIC = 9007, 9008, 9020, 9030, 9031, 9040
GRAY = 9032
# What somebody types: the Families found before 0286, and since.
EXAMPLES = {
    "O'Brien": ({OBRIEN, OTHER}, {OBRIEN, OTHER}),
    "O\u2019Brien": (set(), {OBRIEN, OTHER}),
    "OBrien": (set(), {OBRIEN, OTHER}),
    "O Brien": (set(), {OBRIEN, OTHER}),
    "O'Brien, Mary": (set(), {OBRIEN, OTHER}),
    "O'Brien John": (set(), {OBRIEN, OTHER}),
    "John and Mary O'Brien": (set(), {OBRIEN, OTHER}),
    "Mary  O'Brien": (set(), {OBRIEN, OTHER}),
    "O'Brien ": (set(), {OBRIEN, OTHER}),
    "M O'Brien": (set(), {OBRIEN, OTHER}),
    "123 Main St": ({OBRIEN}, {OBRIEN}),
    "123 Main St.": (set(), {OBRIEN}),
    "123 Main Street": (set(), {OBRIEN}),
    "123 Main Stre": (set(), {OBRIEN}),
    "123 Main Street, Springfield": (set(), {OBRIEN}),
    "obrien main": (set(), {OBRIEN}),
    "45 N Oak Ave": (set(), {NUNEZ}),
    "45 North Oak Avenue": ({NUNEZ}, {NUNEZ}),
    "saint clair": (set(), {NUNEZ}),
    "Nunez": (set(), {NUNEZ}),
    "NÚÑEZ": ({NUNEZ}, {NUNEZ}),
    "Nu\u0301n\u0303ez": (set(), {NUNEZ}),
    # Letters that no accent rule takes apart.
    "Weiss": (set(), {NORDIC}),
    "ince soren": (set(), {NORDIC}),
    # "Lane" is a name too: the Mary on "Oak Lane", but not the one on "Oak Ln".
    "Mary Lane": ({LANE}, {LANE, GRAY}),
    "Lane": ({LANE, GRAY}, {LANE, GRAY}),
    # Numbers: DUID and envelope number, in part when typed alone, whole beside
    # other words.
    "9007": ({OBRIEN}, {OBRIEN}),
    "4120": ({OBRIEN}, {OBRIEN}),
    "412": ({OBRIEN}, {OBRIEN}),
    "O'Brien 4120": (set(), {OBRIEN}),
    "O'Brien 412": (set(), set()),
    # A telephone number, however it is written, from seven digits.
    "502-555-0123": (set(), {OBRIEN}),
    "(502) 555.0123": (set(), {OBRIEN}),
    "\u202a+1 (502)\u00a0555\u20110123\u202c": (set(), {OBRIEN}),
    # The sample Family's is 202-555-0123.
    "5550123": (set(), {1, OBRIEN}),
    "555-0123 John": (set(), {OBRIEN}),
    "502-555-0123 ext 4": (set(), {OBRIEN}),
    "502-555-0123 ext. 4 John": (set(), {OBRIEN}),
    "502 555 0188": (set(), {OBRIEN}),
    "502-555-0199": (set(), {NUNEZ}),
    "555-012": (set(), set()),
    "0123": (set(), set()),
    # An inactive Member's number and addresses that the page does not show.
    "502-555-0177": (set(), set()),
    "son@example.org": (set(), set()),
    "office@example.org": (set(), set()),
    "John.OBrien@Example.org": (set(), {OBRIEN}),
    "john.obrien@": (set(), {OBRIEN}),
    "<john.obrien@example.org>,": (set(), {OBRIEN}),
    "obrien john.obrien@example.org": (set(), {OBRIEN}),
    # Marks are never a pattern, and alone they find nothing.
    "%": (set(), set()),
    "J__n": (set(), set()),
    "J.*n": (set(), set()),
    "[a-z]+": (set(), set()),
    "\\": (set(), set()),
    "@": (set(), set()),
    "@.": (set(), set()),
    # A guess at another spelling is not made.
    "Obrian": (set(), set()),
}


def examples():
    """The Families of ``EXAMPLES``."""
    data = response_source()
    add_family(
        data,
        OBRIEN,
        "O'Brien",
        [
            {
                "firstName": "John",
                "emailAddress": "john.obrien@example.org",
                "mobilePhone": "+15025550188;ext=12",
            },
            "Mary",
            {
                "firstName": "Rory",
                "memberType": "Son",
                "emailAddress": "son@example.org",
            },
            {
                "firstName": "Gone",
                "memberStatus": "Inactive",
                "homePhone": "502-555-0177",
            },
        ],
        address=("123 Main St", "Springfield", "KY", "40000"),
        phones={"familyHomePhone": "(502) 555-0123 ext. 4"},
        envelopeNumber=4120,
        eMailAddress="office@example.org",
    )
    add_family(
        data,
        OTHER,
        "O'Brien",
        ["John", "Mary"],
        address=("88 Hill Rd", "Springfield", "KY", "40000"),
    )
    add_family(
        data,
        NUNEZ,
        "Núñez",
        ["Ana"],
        address=("45 North Oak Avenue", "St. Clair", "KY", "40001"),
        phones={"primaryPhone": "555-0199"},
    )
    add_family(data, LANE, "Lane", ["Mary"], address=("6 Hill Rd", "Town", "KY"))
    add_family(data, SMITH, "Smith", ["Mary"], address=("8 Oak Ln", "Town", "KY"))
    add_family(data, GRAY, "Gray", ["Mary"], address=("3 Oak Lane", "Town", "KY"))
    add_family(data, NORDIC, "Weiß", ["Søren", "İnce"])
    return data


def test_each_typed_word_finds_the_family(response_service):
    """The issue's examples, before and after, whatever the order or the marks. With
    0303 (#4379) each finds the same Families, and Find a Family the same first."""
    campaign = response_service.campaign
    load(response_service, examples())
    moved = {}
    with transaction.atomic(), connection.cursor() as cursor:
        before = earlier(cursor)
        words = before_0303(cursor)
        for text in EXAMPLES:
            old = likely(cursor, campaign, text, words)
            now = likely(cursor, campaign, text)
            if set(old) != set(now) or old[:1] != now[:1]:
                moved[text] = (old, now)
        results = {
            text: (
                found(cursor, campaign, text, before),
                found(cursor, campaign, text),
            )
            for text in EXAMPLES
        }
        everybody = found(cursor, campaign, "")
        assert found(cursor, campaign, " \t\u00a0") == everybody
        transaction.set_rollback(True)
    wrong = {
        text: result for text, result in results.items() if result != EXAMPLES[text]
    }
    assert not wrong
    assert not moved
    assert len(everybody) == 8


def find(harness, text):
    """Find a Family's rows and its statements, as the web login."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
        CaptureQueriesContext(connection) as queries,
    ):
        answer = find_families(harness.campaign.pk, DirectoryQuery(search=text))
    return answer, len(queries)


def test_the_likely_family_comes_first_however_many_match(response_service):
    """ "Ann Hill" is first among more Joannes and Hannahs on Hill Rd than one page
    of the selection holds, all before her by surname, in one statement."""
    harness, data = response_service, examples()
    for index in range(60):
        add_family(
            data,
            9100 + index,
            "Adams" if index % 2 else "Baker",
            ["Joanne" if index % 3 else "Hannah"],
            address=(f"{index} Hill Rd", "Town", "KY"),
        )
    add_family(data, 9200, "Hill", ["Tom", "Ann"], address=("1 Main St", "Town"))
    load(harness, data)
    answer, statements = find(harness, "Ann Hill")
    assert answer["total"] == 61 and statements == 1
    names = [row["display_name"] for row in answer["rows"]]
    assert names[:2] == ["Hill, Tom and Ann", "Adams, Hannah"] and len(names) == 8
    answer, _ = find(harness, "Mary Lane")
    assert [row["family_duid"] for row in answer["rows"]] == [LANE, GRAY]
    # The directory keeps the order its reader chose.
    listed = page(harness, search="Mary Lane")["rows"]
    assert [row["family_duid"] for row in listed] == [GRAY, LANE]


def test_an_export_holds_the_families_its_words_find(response_service):
    """The file has the page's Families: the same selection reads both."""
    harness = response_service
    load(harness, examples())
    actor = user("admin@example.org").pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_directory_export(
            harness.service.store,
            actor,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(search="Mary O\u2019Brien"),
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
        kept = DirectoryExportSnapshot.objects.get(pk=request.directory_snapshot_id)
        rows = kept.document["rows"]
    assert [row["family_duid"] for row in rows] == [OBRIEN, OTHER]


def test_find_a_family_shows_the_street_and_puts_a_whole_number_first(
    response_service,
):
    """The web login runs the new functions; one selection answers a search, and
    an envelope number that is also part of a telephone number stays first."""
    data = examples()
    add_family(data, 9900, "Aaron", ["Al"], phones={"primaryPhone": "502-555-0142"})
    add_family(data, 9901, "Zimmer", ["Zoe"], envelopeNumber=5550142)
    load(response_service, data)

    answer, statements = find(response_service, "O\u2019Brien, Mary")
    assert statements == 1
    assert [(row["family_duid"], row["street"]) for row in answer["rows"]] == [
        (OBRIEN, "123 Main St"),
        (OTHER, "88 Hill Rd"),
    ]
    answer, statements = find(response_service, "5550142")
    assert statements == 1
    assert [(row["family_duid"], row["street"]) for row in answer["rows"]] == [
        (9901, ""),
        (9900, ""),
    ]


def spelled(rng, text):
    """``text`` as another person may type it, for the earlier search the same."""
    return rng.choice((text, text.upper(), text.lower(), text.title()))


def test_a_search_that_found_a_family_still_finds_it(response_service):
    """Over generated Families, any piece of a name, number or address finds at
    least what it found before 0286, and before 0303 (#4379): the promise that lets
    each rule replace the old."""
    rng = random.Random(4045)
    firsts = ["John", "Mary", "Anne-Marie", "José", "Zoë", "Søren", "J.R."]
    firsts += ["Mary\tAnn", "İpek", "Lê", "D'Arcy"]
    lasts = ["O'Brien", "O\u2019Neil", "Núñez", "Nu\u0301n\u0303ez", "Smith-Jones"]
    lasts += ["St. John", "de la Cruz", "Weiß", "Van  Dyke", "Lane", "And"]
    lasts += ["Straße", "N\u00a0Orr", "Al-Amin (Jr.)", "Æsir"]
    streets = "123 Main St|45 North Oak Avenue|P.O. Box 12|9 St. Clair Ct. #4|1/2 A St"
    data = response_source()
    pieces = []
    for duid in range(300, 340):
        last = rng.choice(lasts)
        names = rng.sample(firsts, rng.randint(1, 3))
        street = rng.choice(streets.split("|"))
        envelope = rng.randint(1, 9999)
        add_family(
            data,
            duid,
            last,
            [{"firstName": name, "nickName": rng.choice(firsts)} for name in names],
            address=(street, rng.choice(("St. Louis", "Coeur d\u2019Alene")), "KY"),
            envelopeNumber=envelope,
        )
        pieces += [f"{names[0]} {last}", f"{last}, {names[0]}", street]
        pieces += [str(duid), str(envelope)]
    load(response_service, data)
    searches = set()
    while len(searches) < 250:
        piece = rng.choice(pieces)
        start = rng.randrange(len(piece))
        text = piece[start : start + rng.randint(1, len(piece))]
        # A search of marks alone names nobody (see EXAMPLES).
        if re.search(r"\w", text):
            searches.add(spelled(rng, text))
    lost, hits = {}, 0
    with transaction.atomic(), connection.cursor() as cursor:
        name, words = earlier(cursor), before_0303(cursor)
        for text in sorted(searches):
            before = found(cursor, response_service.campaign, text, name)
            hits += bool(before)
            before |= found(cursor, response_service.campaign, text, words)
            missing = before - found(cursor, response_service.campaign, text)
            if missing:
                lost[text] = missing
        transaction.set_rollback(True)
    assert not lost
    assert hits > 150, "too few searches found anything before"


def test_0286_check_refuses_what_it_did_not_install():
    """Its DO block passes on today's functions, and refuses the earlier
    selection, a changed helper, a definer and a changed grant."""
    text = FROZEN.read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);$", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    fold = definition_before("9999", "stewardship_search_fold_v1")
    signature = f"{REPORT}(uuid,jsonb,integer)"
    wrong = {
        definition_before("0286", REPORT): "not installed as written",
        fold.replace("'ss'", "'s'"): "not installed as written",
        f"ALTER FUNCTION {signature} SECURITY DEFINER": "not installed as written",
        f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC": "lost or changed",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(acl)
        # As an upgrade runs it, whatever a later migration has installed.
        for name in (
            REPORT,
            "stewardship_search_fold_v1",
            "stewardship_family_search_v1",
        ):
            cursor.execute(definition_before("0287", name))
        cursor.execute(check)
        for statement, message in wrong.items():
            with (
                pytest.raises(DatabaseError, match=f"Migration 0286: .*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(statement)
                cursor.execute(check)
        transaction.set_rollback(True)
