"""Loading only chosen rosters, for a given day, and whose rows go (#2729, #2219).

All are options of ``load_families_and_members``. A caller that gives none
must see no difference at all. ``parishsoft_full_load.json`` holds what the
code before these options asked for, wrote and returned, for the command-line
tools and for Stewardship, so a difference fails here.

When a later change of the loader means to differ, make the recording again in
the root of the repository::

    PYTHONPATH=src python tests/test_parishsoft_chosen_rosters.py > new.json

Compare it with the old one before it takes its place: what differs must be
what was meant to, and nothing else.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import json
import sys
import tempfile
import time
from pathlib import Path

import pytest
from parishsoft_samples import family, member, page
from test_parishsoft_source import response

from parishkit import parishsoft
from parishkit.config import ConfigError
from parishkit.parishsoft import (
    ParishSoftClient,
    ParishSoftConfig,
    RosterChoice,
    load_families_and_members,
)
from parishkit.parishsoft_pagination import IncompleteSourceCollection
from parishkit.parishsoft_source import CoherentParishSoftClient

BASE = "https://example.invalid/api"
RECORDED = Path(__file__).with_name("parishsoft_full_load.json")
# How Stewardship calls the loader (``stewardship/source/loading.py``).
STEWARDSHIP = {
    "active_only": False,
    "parishioners_only": False,
    "include_deceased": True,
    "retain_empty_families": True,
    "load_contributions": False,
    "load_workgroups": False,
}


def person(identifier, household, first, **more):
    """One Member's search row, of four in all."""
    return (
        member(identifier, total=4, row=identifier - 10)
        | {
            "familyDUID": household,
            "firstName": first,
            "lastName": "Example",
            "memberStatus": "Active",
            "memberType": "Head",
            "emailAddress": f"{first}@Example.org",
        }
        | more
    )


def household(identifier, **more):
    """One Family's search row, of two in all."""
    return (
        family(identifier, total=2, row=identifier)
        | {"registeredOrganizationID": 5, "famGroupID": 10, "lastName": "Example"}
        | more
    )


def term(who, start, end=None):
    """One row of a Ministry's roster."""
    return {
        "memberId": who,
        "familyId": 1,
        "ministryRoleName": "Minister",
        "startDate": start,
        "endDate": end,
    }


# Two Families, four Members, and two rosters of each kind but the last, which
# has an empty one too. Two Ministries have the same name.
PARISH = {
    "organizations/search": [{"organizationID": 5, "organizationReportName": "St. X"}],
    "families/search": [
        household(1, eMailAddress="Home@Example.org"),
        household(2, familyParticipationStatus="Inactive"),
    ],
    "families/group/lookup/list": [{"famGroupID": 10, "famGroup": "Active"}],
    "members/search": [
        person(11, 1, "Ann"),
        person(12, 1, "Bob"),
        person(13, 1, "Cleo", memberStatus="Inactive"),
        person(14, 2, "Dan"),
    ],
    "families/workgroup/list": [
        {
            "workgroupDUID": duid,
            "workgroupID": duid,
            "workgroupName": name,
            "recordCount": 2,
            "rowNum": row,
        }
        for row, (duid, name) in enumerate([(100, "Ushers"), (101, "Choir")], 1)
    ],
    "families/workgroup/100/list": page([{"familyId": 1, "email": "A@Example.org"}]),
    "families/workgroup/101/list": page([{"familyId": 2}]),
    "members/contact/list": [{"memberDUID": 11, "nickName": "Annie"}],
    "members/workgroup/lookup/list": page(
        [{"id": 200, "name": "Council"}, {"id": 201, "name": "Lectors"}]
    ),
    "members/workgroup/200/list": page(
        [{"memberId": 11, "familyId": 1}, {"memberId": 13, "familyId": 1}]
    ),
    "members/workgroup/201/list": page([{"memberId": 12, "familyId": 1}]),
    "ministry/type/list": page(
        [
            {"id": 300, "name": "Readers"},
            {"id": 301, "name": "Readers"},
            {"id": 302, "name": "Nobody"},
        ]
    ),
    "ministry/300/minister/list": page(
        [term(11, "2000-01-01"), term(12, "2000-01-01", "2001-01-01")]
    ),
    "ministry/301/minister/list": page([term(12, "2000-01-01")]),
    "ministry/302/minister/list": page([]),
}


class Parish:
    """A made-up ParishSoft: each list's rows at the first request, then none."""

    def __init__(self):
        """Nothing has been asked yet."""
        self.headers = {}
        self.calls = []

    def _answer(self, method, url, options):
        """Record the whole request, and answer it from ``PARISH``."""
        endpoint = url.removeprefix(f"{BASE}/")
        asked = [call[1] for call in self.calls].count(endpoint)
        values = options.get("json") or options.get("params")
        self.calls.append([method, endpoint, values])
        return response([] if asked else copy.deepcopy(PARISH[endpoint]))

    def get(self, url, **options):
        """Answer a GET."""
        return self._answer("GET", url, options)

    def post(self, url, **options):
        """Answer a POST."""
        return self._answer("POST", url, options)

    @property
    def endpoints(self):
        """Each list that was asked for, once, in order."""
        return list(dict.fromkeys(call[1] for call in self.calls))


def tools(folder, parish=None):
    """The command-line tools' client, with a cache in ``folder``."""
    config = ParishSoftConfig(
        api_key="SYNTHETIC", cache_dir=folder, cache_limit=None, api_base_url=BASE
    )
    return ParishSoftClient(config, session=parish or Parish())


def stewardship(folder, parish=None):
    """Stewardship's strict client."""
    config = ParishSoftConfig(api_key="SYNTHETIC", cache_dir=folder, api_base_url=BASE)
    return CoherentParishSoftClient(
        config, organization_id=5, session=parish or Parish()
    )


def plain(value, above=()):
    """``value`` as JSON; a record inside itself becomes ``"(above)"``."""
    if id(value) in above:
        return "(above)"
    above = (*above, id(value))
    if isinstance(value, dict):
        return {str(key): plain(item, above) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item, above) for item in value]
    return str(value) if isinstance(value, dt.date) else value


def collections(data):
    """The thirteen collections and the organization, without the choice."""
    return {
        field.name: plain(getattr(data, field.name))
        for field in dataclasses.fields(data)
        if field.name != "rosters"  # It came with these options.
    }


def full_load(client, folder, options):
    """All that a load without the new options asks for, writes and returns."""
    reported = []
    data = load_families_and_members(
        client, progress=lambda *event: reported.append(list(event)), **options
    )
    return {
        "requests": client.session.calls,
        "progress": reported,
        "cache": {
            path.name: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(folder.glob("*"))
        },
        "data": collections(data),
    }


# Who loads, with which client and options.
CALLERS = [("tools", tools, {}), ("stewardship", stewardship, STEWARDSHIP)]


def record() -> None:
    """Write a new recording to standard output (see the top of this file)."""
    found = {}
    for name, make, options in CALLERS:
        with tempfile.TemporaryDirectory() as folder:
            found[name] = full_load(make(Path(folder)), Path(folder), options)
    sys.stdout.write(json.dumps(found, indent=1) + "\n")


@pytest.mark.parametrize("name,make,options", CALLERS)
def test_without_the_options_nothing_differs(tmp_path, name, make, options):
    """The same requests in the same order, cache files and data as before."""
    found = json.loads(json.dumps(full_load(make(tmp_path), tmp_path, options)))
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))[name]
    for part in ("requests", "progress", "cache", "data"):
        assert found[part] == recorded[part], part
    # Dictionaries are equal in any order, but their order is a loop's order.
    assert json.dumps(found) == json.dumps(recorded)


# What every load asks for, and no roster.
PEOPLE = [
    "organizations/search",
    "families/search",
    "families/group/lookup/list",
    "members/search",
    "members/contact/list",
]
NAMES = {
    "family_workgroups": "families/workgroup/list",
    "member_workgroups": "members/workgroup/lookup/list",
    "ministries": "ministry/type/list",
}


@pytest.mark.parametrize("make", [tools, stewardship])
@pytest.mark.parametrize(
    "chosen,asked",
    [
        ({}, []),
        ({"ministries": {301}}, ["ministry/301/minister/list"]),
        (
            {"ministries": {302, 300}, "member_workgroups": {200}},
            [
                "members/workgroup/200/list",
                "ministry/300/minister/list",
                "ministry/302/minister/list",
            ],
        ),
        ({"family_workgroups": {101}}, ["families/workgroup/101/list"]),
        # One that ParishSoft no longer has: its names are read, and no roster.
        ({"ministries": {999}}, []),
    ],
)
def test_only_the_chosen_rosters_are_asked_for(tmp_path, make, chosen, asked):
    """Of each kind that is used the names too. The strict client's own paging
    gets the same lists."""
    client = make(tmp_path)
    data = load_families_and_members(client, rosters=RosterChoice(**chosen))
    wanted = {*PEOPLE, *asked, *(NAMES[kind] for kind in chosen)}
    assert set(client.session.endpoints) == wanted
    assert data.rosters == RosterChoice(**chosen)
    assert 999 not in data.ministry_types
    rosters = [
        *data.family_workgroup_memberships,
        *data.member_workgroup_memberships,
        *data.ministry_type_memberships,
    ]
    assert rosters == [
        int(path.split("/")[-2 if "work" in path else 1]) for path in asked
    ]


def test_the_people_and_the_loaded_rosters_are_those_of_a_full_load(tmp_path):
    """Nobody is added or left out for want of a roster, and each roster that
    is loaded has the same rows."""
    full = load_families_and_members(tools(tmp_path / "full"))
    some = load_families_and_members(
        tools(tmp_path / "some"),
        rosters=RosterChoice(ministries={300, 302}, member_workgroups={200}),
    )
    links = {"py ministries", "py workgroups"}
    links |= {"py member workgroups", "py family workgroups", "py family", "py members"}
    for name in ("families", "members"):
        before, after = getattr(full, name), getattr(some, name)
        assert list(before) == list(after)
        for identifier, record in after.items():
            assert {k: v for k, v in record.items() if k not in links} == {
                k: v for k, v in before[identifier].items() if k not in links
            }
    assert some.ministry_types == full.ministry_types
    for name in ("member_workgroup_memberships", "ministry_type_memberships"):
        before = getattr(full, name)
        for identifier, roster in getattr(some, name).items():
            assert roster == before[identifier]


def test_a_roster_that_was_not_loaded_is_no_empty_one(tmp_path):
    """Nobody may take it for memberships that have ended."""
    data = load_families_and_members(
        tools(tmp_path), rosters=RosterChoice(ministries={302})
    )
    assert data.ministry_type_memberships[302]["membership"] == []
    assert 300 in data.ministry_types and 300 not in data.ministry_type_memberships
    assert data.rosters.ministries == {302}
    full = load_families_and_members(tools(tmp_path))
    assert full.rosters is None


@pytest.mark.parametrize("first", [None, RosterChoice(ministries={301})])
def test_the_cache_of_one_load_serves_the_other(tmp_path, first):
    """Each roster has a file of its own, so a full load after one of a few
    asks for the others alone, and finds what it finds without a cache."""
    load_families_and_members(tools(tmp_path), rosters=first)
    client = tools(tmp_path)
    second = RosterChoice(ministries={301}) if first is None else None
    data = load_families_and_members(client, rosters=second)
    # The organization is always asked for.
    rest = {
        "organizations/search",
        "families/workgroup/list",
        "families/workgroup/100/list",
        "families/workgroup/101/list",
        "members/workgroup/lookup/list",
        "members/workgroup/200/list",
        "members/workgroup/201/list",
        "ministry/300/minister/list",
        "ministry/302/minister/list",
    }
    asked = set(client.session.endpoints)
    assert asked == (rest if second is None else {"organizations/search"})
    alone = load_families_and_members(tools(tmp_path / "alone"), rosters=second)
    assert collections(data) == collections(alone)


def current(data, member_id):
    """The Ministries that a Member is in on the day of the load."""
    return [each["id"] for each in data.members[member_id]["py ministries"].values()]


@pytest.mark.parametrize(
    "day,ministries",
    [
        (dt.date(1999, 12, 31), []),
        (dt.date(2000, 1, 1), [300]),
        (dt.date(2000, 12, 31), [300]),
        (dt.date(2001, 1, 1), []),
    ],
)
def test_the_given_day_decides_which_memberships_are_current(tmp_path, day, ministries):
    """Its first day counts, and its last doesn't. The rows are kept."""
    data = load_families_and_members(
        tools(tmp_path), today=day, rosters=RosterChoice(ministries={300})
    )
    assert current(data, 12) == ministries
    assert len(data.ministry_type_memberships[300]["membership"]) == 2


def test_without_a_day_the_clock_is_read_as_before(tmp_path, monkeypatch):
    """For each membership as it is linked, after the last request, by the one
    function that reads the computer's own date."""
    seen = []
    judge = parishsoft.ministry_membership_is_current
    client = tools(tmp_path)

    def watched(row, **given):
        """Note the day it was given and how many requests there were."""
        seen.append((given, len(client.session.calls)))
        return judge(row, **given)

    monkeypatch.setattr(parishsoft, "ministry_membership_is_current", watched)
    load_families_and_members(client)
    assert seen == [({"today": None}, len(client.session.calls))] * 3


@pytest.fixture
def evening(monkeypatch):
    """9 PM on July 1 in New York, when it is July 2 in UTC already."""
    now = dt.datetime(2026, 7, 2, 1, tzinfo=dt.UTC).timestamp()
    with monkeypatch.context() as clock:
        clock.setenv("TZ", "America/New_York")
        clock.setattr(time, "time", lambda: now)
        time.tzset()
        assert dt.date.today() == dt.date(2026, 7, 1)
        yield
    time.tzset()


def test_without_a_day_it_is_the_computers_own_and_not_utcs(evening):
    """A membership that ends tomorrow is current, and one that begins then
    isn't yet."""
    judge = parishsoft.ministry_membership_is_current
    assert judge({"startDate": "2026-06-01", "endDate": "2026-07-02"})
    assert not judge({"startDate": "2026-07-02"})


def test_a_year_of_giving_counts_from_the_given_day(tmp_path, monkeypatch):
    """Only when no start date is given."""
    starts = []
    monkeypatch.setattr(parishsoft, "load_funds", lambda *_: {})
    monkeypatch.setattr(parishsoft, "load_pledges", lambda *_: {})
    monkeypatch.setattr(
        parishsoft,
        "load_contribution_details",
        lambda *_, start_date: starts.append(start_date) or {},
    )
    for number, wanted in enumerate([True, "2024-05-06"]):
        load_families_and_members(
            tools(tmp_path / str(number)),
            load_contributions=wanted,
            today=dt.date(2026, 7, 1),
        )
    assert starts == ["2025-07-01", "2024-05-06"]


@pytest.fixture
def moved(monkeypatch):
    """Ann's rows name Family 2, which she left and which is inactive. Dan is
    active, but his Family is that one, though one of his rows names another.
    Cleo is inactive herself."""
    changed = {
        "families/group/lookup/list": [
            {"famGroupID": 10, "famGroup": "Active"},
            {"famGroupID": 11, "famGroup": "Inactive"},
        ],
        "families/search": [household(1), household(2, famGroupID=11)],
        "members/workgroup/200/list": page(
            [
                {"memberId": 11, "familyId": 2},
                {"memberId": 13, "familyId": 1},
                {"memberId": 14, "familyId": 1},
            ]
        ),
        "ministry/300/minister/list": page(
            [
                term(11, "2000-01-01") | {"familyId": 2},
                term(12, "2000-01-01"),
                term(14, "2000-01-01") | {"familyId": 2},
            ]
        ),
    }
    for endpoint, rows in changed.items():
        monkeypatch.setitem(PARISH, endpoint, rows)


@pytest.mark.parametrize("make", [tools, stewardship])
@pytest.mark.parametrize(
    "rosters",
    [
        None,
        RosterChoice(
            family_workgroups={100, 101}, member_workgroups={200}, ministries={300}
        ),
    ],
)
@pytest.mark.parametrize(
    "options,workgroup,ministry",
    [
        ({}, [14], [12]),
        ({"rows_follow_member": False}, [14], [12]),
        ({"rows_follow_member": True}, [11], [11, 12]),
    ],
)
def test_a_row_that_names_a_former_family(
    tmp_path, moved, make, rosters, options, workgroup, ministry
):
    """With the option it stays as long as its Member does, and goes with the
    Member, whether that one is inactive or dropped with a Family. A Family's
    own rows go with the Family either way."""
    data = load_families_and_members(
        make(tmp_path), parishioners_only=False, rosters=rosters, **options
    )
    assert list(data.members) == [11, 12] and list(data.families) == [1]

    def who(roster, field):
        return [row[field] for row in roster["membership"]]

    council = data.member_workgroup_memberships[200]
    assert who(council, "py member duid") == workgroup
    readers = data.ministry_type_memberships[300]
    assert who(readers, "py member duid") == ministry
    ushers, choir = (data.family_workgroup_memberships[each] for each in (100, 101))
    assert who(ushers, "py family duid") == [1]
    assert who(choir, "py family duid") == []


@pytest.mark.parametrize("follow", [False, True])
def test_a_row_that_names_no_member_goes_with_its_family(
    tmp_path, moved, monkeypatch, follow
):
    """As before. One that names neither stays. The strict client refuses
    both."""
    rows = [{"familyId": 1}, {"familyId": 2}, {"note": "neither"}]
    monkeypatch.setitem(PARISH, "members/workgroup/200/list", page(rows))
    data = load_families_and_members(
        tools(tmp_path), parishioners_only=False, rows_follow_member=follow
    )
    left = data.member_workgroup_memberships[200]["membership"]
    assert [row.get("familyId") for row in left] == [1, None]
    with pytest.raises(IncompleteSourceCollection):
        load_families_and_members(stewardship(tmp_path / "strict"))


@pytest.mark.parametrize(
    "options,words",
    [
        ({"rows_follow_member": None}, "rows_follow_member"),
        ({"rosters": {300}}, "RosterChoice"),
        ({"today": "2027-01-01"}, "today"),
        ({"today": dt.datetime(2027, 1, 1)}, "today"),
        (
            {
                "rosters": RosterChoice(member_workgroups={200}),
                "load_workgroups": False,
            },
            "not loaded",
        ),
        (
            {
                "rosters": RosterChoice(family_workgroups={100}),
                "load_workgroups": False,
            },
            "not loaded",
        ),
    ],
)
def test_options_that_make_no_sense_are_refused_before_any_request(
    tmp_path, options, words
):
    """As the other options are."""
    client = tools(tmp_path)
    with pytest.raises(ConfigError, match=words):
        load_families_and_members(client, **options)
    assert not client.session.calls


@pytest.mark.parametrize("ids", ["300", 300, ["300"], [True], [None]])
def test_a_choice_takes_whole_numbers_only(ids):
    """A number as text would match nothing, and look like a missing roster."""
    with pytest.raises(ConfigError, match="ministries"):
        RosterChoice(ministries=ids)


def test_a_choice_is_kept_as_given(tmp_path):
    """Whatever collection it came in, and with workgroups off for ministries."""
    given = [300, 300]
    choice = RosterChoice(ministries=given)
    given.append(301)
    assert choice == RosterChoice(ministries={300}) and hash(choice)
    client = tools(tmp_path)
    data = load_families_and_members(client, rosters=choice, load_workgroups=False)
    assert list(data.ministry_type_memberships) == [300]


if __name__ == "__main__":
    record()
