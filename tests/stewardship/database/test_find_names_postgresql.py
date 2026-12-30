"""A Family is found by more of its Members' names (#4379, frozen migration 0303).

By a middle or maiden name and a suffix, by a name of several words typed as one, and
with the words that people write around a name. ``test_family_search_postgresql.py``
has the rule before it, whose examples still hold.
"""

import json
import re

import pytest
from django.db import DatabaseError, connection, transaction

from .earlier_guards import definition_before
from .plan_work import analyze_all, nested_plans, rows_visited
from .response_builders import response_source
from .test_directories_postgresql import page
from .test_family_search_postgresql import (
    READER,
    REPORT,
    add_family,
    before_0303,
    find,
    likely,
    load,
)
from .test_hide_gone_members_postgresql import SCHEMA_FILES

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (SCHEMA_FILES / "migrations/0303_find_names.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
# As 0303 found them, and as it left them, whatever a later file does.
BEFORE = {name: definition_before("0303", name) for name in (READER, REPORT)}
AFTER = {name: definition_before("0303~", name) for name in (READER, REPORT)}


def child(first, **fields):
    """A Member who is no head, so the Family's shown name has no trace of them."""
    return {"firstName": first, "memberType": "Son", **fields}


# Each Family: its last name, its Members and its street.
FAMILIES = {
    "middle Ann": ("Smith", [{"firstName": "Mary", "middleName": "Ann"}, "John"], ""),
    "child Ann": ("Smith", ["Bob", child("Ann")], ""),
    "stepchild": ("Jones", ["Al", child("Ann", lastName="Smith")], ""),
    "Joanne": ("Smith", ["Joanne"], ""),
    "Smith-Jones": ("Smith-Jones", ["Eve"], ""),
    "née Hill": (
        "Baker",
        [{"firstName": "Ruth", "middleName": "J", "maidenName": "Hill"}],
        "1 Main St",
    ),
    "Hill": ("Hill", ["Tom"], ""),
    "Hillman": ("Hillman", ["Al"], ""),
    "Churchill": ("Churchill", ["Wim"], ""),
    "de la Cruz": ("de la Cruz", ["Ana"], ""),
    "Garcia": ("Garcia de la Cruz", ["Leo"], ""),
    "step Cruz": ("Bell", ["Kim", child("Flo", lastName="de la Cruz")], ""),
    "Van Dyke": ("Van Dyke", ["Piet"], ""),
    "née van der Berg": (
        "Novak",
        [
            {"firstName": "Ida", "maidenName": "van der Berg"},
            {
                "firstName": "Gone",
                "maidenName": "Quibell",
                "middleName": "Quill",
                "memberStatus": "Inactive",
            },
        ],
        "",
    ),
    "née Chill": ("Zorn", [{"firstName": "Uma", "maidenName": "Chill"}], ""),
    "Williams": ("Williams", ["Hal"], ""),
    "William": ("William", ["Hal"], ""),
    "first William": ("Acker", ["William"], ""),
    "Rose": ("Rose", ["Ned"], ""),
    "Elm Dr": ("Ogden", ["Max"], "5 Elm Dr N"),
    "Family Cir": ("Pratt", ["Sue"], "7 Family Cir"),
    "junior": ("Reyes", [{"firstName": "Luis", "suffix": "Jr."}], ""),
    "Family": ("Family", ["Fay"], ""),
    "The": ("The", ["Theo"], ""),
    "Oak Dr": ("Adams", ["Joe"], "45 Oak Dr"),
    "Oak Ln": ("Adams", ["Fay"], "45 Oak Ln"),
    "4120 Elm": ("Aaron", ["Cy"], "4120 Elm St"),
}
DUIDS = {name: 9101 + index for index, name in enumerate(FAMILIES)}
NAMES = {duid: name for name, duid in DUIDS.items()}
SMITHS = ["child Ann", "Joanne", "middle Ann", "Smith-Jones", "stepchild"]
# What somebody types: the Families found, as Find a Family lists them.
SEARCHES = {
    # A first name before a middle name, and that before a part of a first name.
    "Ann Smith": ["child Ann", "stepchild", "middle Ann", "Joanne"],
    "Ann": ["stepchild", "child Ann", "middle Ann", "Joanne"],
    # A whole word, its start, a maiden name, a part of a word.
    "Hill": ["Hill", "Hillman", "née Hill", "Churchill", "née Chill"],
    "Chill": ["née Chill", "Churchill"],
    "Ruth Hill": ["née Hill"],
    "Reyes, Jr.": ["junior"],
    # A single letter is a middle name only beside two other words.
    "Ruth J Baker": ["née Hill"],
    "J Baker": [],
    # A name typed as one word, from any of its words on; from five letters.
    "Delacruz": ["de la Cruz", "Garcia", "step Cruz"],
    "delac": ["de la Cruz", "Garcia", "step Cruz"],
    "dela": [],
    "acruz": [],
    "DeLaCruz Ana": ["de la Cruz"],
    "Vandyke": ["Van Dyke"],
    "Smithjones": ["Smith-Jones"],
    "Maryann": ["middle Ann"],
    "Vanderberg": ["née van der Berg"],
    # Never an address.
    "mainst": [],
    # The words around a name.
    "Smith family": SMITHS,
    "The Smith Family": SMITHS,
    "The Smiths": SMITHS,
    "Smiths": [],
    "The Joneses": ["stepchild", "Smith-Jones"],
    "The Roses": ["Rose"],
    # A last name that is a first name with an s: no first name counts.
    "The Williams family": ["Williams", "William"],
    "The Williams": ["Williams", "William"],
    "Dr. Smith": SMITHS,
    "Mr. and Mrs. John Smith": ["middle Ann"],
    "Ms Ruth Baker": ["née Hill"],
    # Alone, or as somebody's name, they still count.
    "Family": ["Family", "Family Cir"],
    "The Family": ["Family", "Family Cir"],
    "Fay Family": ["Family", "Oak Ln"],
    "The": ["The"],
    "Theo The": ["The"],
    # "Dr" is a street too.
    "45 Oak Dr": ["Oak Dr"],
    "45 Oak Drive": ["Oak Dr"],
    "45 Oak Dr, Town": ["Oak Dr"],
    # A word that is left out still tells that the next one is a street's.
    "Ogden Dr North": ["Elm Dr"],
    "Family Circle": ["Family Cir"],
    # An inactive Member's names are not searched.
    "Quibell": [],
    "Quill": [],
    # The number comes first, as when it is typed alone.
    "4120": ["Oak Ln", "4120 Elm"],
    "Envelope 4120": ["Oak Ln", "4120 Elm"],
    "envelope #412": ["4120 Elm", "Oak Ln"],
    # The one Family's DUID is the other's envelope number.
    f"DUID {DUIDS['The']}": ["The", "Oak Dr"],
    f"Envelope {DUIDS['The']}": ["Oak Dr", "The"],
}
# Those that find nothing, on purpose.
UNFOUND = {"Quibell", "Quill", "J Baker", "dela", "acruz", "mainst", "Smiths"}


ENVELOPES = {"Oak Ln": 4120, "Oak Dr": DUIDS["The"]}


def names():
    """The Families of ``FAMILIES``."""
    data = response_source()
    for name, (last, members, street) in FAMILIES.items():
        number = {"envelopeNumber": ENVELOPES[name]} if name in ENVELOPES else {}
        address = (street, "Town", "KY") if street else None
        add_family(data, DUIDS[name], last, members, address=address, **number)
    return data


def test_each_name_finds_the_family_in_its_place(response_service):
    """Every case, with the likely Family first. What the earlier rule found is
    still found, and what it put first is still first, but for the exceptions."""
    campaign = response_service.campaign
    load(response_service, names())
    wrong, earlier = {}, {}
    with transaction.atomic(), connection.cursor() as cursor:
        before = before_0303(cursor)
        for text, expected in SEARCHES.items():
            now = [NAMES[duid] for duid in likely(cursor, campaign, text)]
            if now != expected:
                wrong[text] = now
            old = [NAMES[duid] for duid in likely(cursor, campaign, text, before)]
            if set(old) - set(now) or old[:1] != now[: len(old[:1])]:
                earlier[text] = (old, now)
        transaction.set_rollback(True)
    assert not wrong
    # The box moved the exact number up by itself before (``_exact_rows``), and a
    # whole maiden name is now before a chance part of a last name.
    assert set(earlier) == {"4120", "Chill"}
    assert all(set(old) <= set(now) for old, now in earlier.values())
    assert {text for text, found in SEARCHES.items() if not found} == UNFOUND


def test_a_letter_alone_reads_no_middle_name(response_service):
    """The directory takes one letter: a middle initial doesn't list its Family."""
    load(response_service, names())
    listed = {row["family_duid"] for row in page(response_service, search="J")["rows"]}
    assert DUIDS["stepchild"] in listed and DUIDS["née Hill"] not in listed


def test_a_match_does_not_say_which_name_it_was(response_service):
    """A maiden name finds the Family and is nowhere in its row, as the first name of
    a child is not; the directory keeps the order its reader chose."""
    load(response_service, names())
    answer, statements = find(response_service, "Ruth Hill")
    assert statements == 1 and answer["total"] == 1
    assert answer["rows"][0]["display_name"] == "Baker, Ruth"
    assert "Hill" not in json.dumps(answer["rows"], default=str)
    rows = page(response_service, search="Hill")["rows"]
    assert [NAMES[row["family_duid"]] for row in rows] == [
        "née Hill",
        "Churchill",
        "Hill",
        "Hillman",
        "née Chill",
    ]
    assert "Hill" not in json.dumps(rows[0], default=str)


# The most rows that the new steps may visit for one Family of three Members. A step
# that went through every Family for each would visit hundreds.
PER_FAMILY = 100


def test_a_search_reads_little_more_than_before(response_service):
    """The rows that a search visits for a Family beyond what the earlier one did, with
    each of the two ways a session may plan it, and with statistics old and new. Both
    find as many Families, so only the steps differ; "smith" is long enough for the
    joined names to be read, "ann main" is not."""
    data, families = names(), 300
    for index in range(families):
        add_family(
            data,
            20000 + index,
            ("Smith", "de la Cruz", "Van Dyke")[index % 3],
            ["John", {"firstName": "Mary", "maidenName": "Hill"}, child("Ann")],
            address=(f"{index} Main St", "Town", "KY"),
        )
    load(response_service, data)

    def visited(function, text, plan):
        """The rows for each Family, in every step of the search."""
        filters = {"reason": "any", "phone": "any", "response": "any"}
        parameters = {
            "filters": filters | {"search": text, "sort": "likely"},
            "postal": False,
            "exact": False,
            "family_id": None,
        }
        plans = nested_plans(
            f"SELECT {function}(%s,%s::jsonb,1)",
            [response_service.campaign.pk, json.dumps(parameters)],
            {"auto_explain.log_min_duration": "1", "plan_cache_mode": plan},
        )
        return sum(map(rows_visited, plans)) / families

    texts, more = ("smith", "ann main"), {}
    with connection.cursor() as cursor:
        before = before_0303(cursor)
        for text in texts:
            campaign = response_service.campaign
            old = likely(cursor, campaign, text, before)
            assert len(old) == len(likely(cursor, campaign, text)) >= 100, text
    try:
        for statistics in ("old", "new"):
            if statistics == "new":
                analyze_all()
            for text in texts:
                for plan in ("force_custom_plan", "force_generic_plan"):
                    old, now = (visited(one, text, plan) for one in (before, REPORT))
                    assert old > 0 and now > 0
                    more[statistics, text, plan] = round(now - old)
    finally:
        # Measured in sessions of their own, so nothing rolls the two back.
        with connection.cursor() as cursor:
            cursor.execute(f"DROP FUNCTION {before}(uuid,jsonb,integer)")
            cursor.execute(f"DROP FUNCTION {READER}_before_0303(text)")
    assert len(more) == 8
    assert {case: rows for case, rows in more.items() if rows > PER_FAMILY} == {}


# --- The migration ----------------------------------------------------------------

SIGNATURES = {
    READER: f"public.{READER}(text)",
    REPORT: f"public.{REPORT}(uuid,jsonb,integer)",
}
WRITTEN, KEPT = "a function is not installed as written", "a replaced function lost"
FOLD = "stewardship_search_fold_v1"
REFUSED = {
    "earlier reader": (BEFORE[READER], WRITTEN),
    "earlier directory": (BEFORE[REPORT], WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURES[REPORT]} SECURITY DEFINER", WRITTEN),
    "search path": (
        f"ALTER FUNCTION {SIGNATURES[READER]} SET search_path TO public",
        WRITTEN,
    ),
    "volatile": (f"ALTER FUNCTION {SIGNATURES[REPORT]} VOLATILE", WRITTEN),
    "jit": (f"ALTER FUNCTION {SIGNATURES[REPORT]} RESET jit", WRITTEN),
    "grant": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURES[READER]} FROM PUBLIC", KEPT),
    # A fold that drops the character which keeps the names apart.
    "fold": (
        definition_before("9999", FOLD).replace(r"\u3000-\u303f", r"\u3000-\ue000"),
        "the search does not read text as declared",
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
            pytest.raises(DatabaseError, match=f"Migration 0303: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
