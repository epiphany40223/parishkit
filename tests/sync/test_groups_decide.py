"""Who should be in a Google Group, and what to change (#2220).

The rules are compared with those of ``pk-sync-ps-to-ggroup`` over made-up
parishes and groups. Nobody here exists, and nothing is asked of a service.
"""

import datetime as dt
import random
from collections import Counter
from types import SimpleNamespace

import pytest

from parishkit.parishsoft import (
    link_member_ministries,
    link_member_workgroups,
    make_member_friendly_names,
    ministry_membership_is_current,
)
from parishkit.sync.google_groups import addresses
from parishkit.sync.google_groups.decide import (
    Entry,
    Person,
    Plan,
    What,
    compare,
    mail_domains,
    people,
    unmatched,
)
from parishkit.sync.google_groups.manifest import Config, Rule
from parishkit.sync.jobs.missing import MissingReference
from parishkit.sync.parishsoft import data

from .groups_tool import (
    GroupSync,
    Selector,
    StaticMember,
    compute_actions,
    desired_members,
)

TODAY = dt.date(2027, 1, 2)
LECTORS, USHERS, COUNCIL, CHAIRS = 1, 2, 101, 102
MAIL = frozenset({"gmail.com"})


def member(number, first, email):
    """A member, as the dataset gives one."""
    return data.Member(
        memberDUID=number,
        familyDUID=1,
        firstName=first,
        lastName="Example",
        emailAddress=email,
    )


def parish(members, ministries=None, workgroups=None, missing=()):
    """A parish with these rosters: by ID, rows of a member's number and role."""
    people = {each["memberDUID"]: each for each in members}
    make_member_friendly_names(people)

    def rosters(kind, given):
        """Those of one kind."""
        found = {
            number: data.Roster(
                number,
                f"{number}",
                tuple(data.Row(people[who], role) for who, role in rows),
            )
            for number, rows in given.items()
        }
        return data.Rosters(kind, {*given, *missing}, found, {}, False)

    return data.Parish(
        {},
        people,
        rosters(data.MINISTRY, ministries or {}),
        rosters(data.MEMBER_WORKGROUP, workgroups or {}),
        rosters(data.FAMILY_WORKGROUP, {}),
    )


@pytest.fixture
def four():
    """Ann leads the lectors, Bob and Cal are in it, and Dee is an usher."""
    return parish(
        [
            member(1, "Ann", "ann@example.org; ann@staff.example.org"),
            member(2, "Bob", "bob@example.org"),
            member(3, "Cal", None),
            member(4, "Dee", "dee@example.org"),
        ],
        {
            LECTORS: [(1, "Chairperson"), (2, "Member"), (3, "Member")],
            USHERS: [(4, "Greeter")],
        },
        {COUNCIL: [(2, ""), (4, "")], CHAIRS: [(1, "")]},
    )


def rule(*sources, **more):
    """A rule with these sources."""
    return Rule(group="g1", sources=list(sources), **more)


def roles(found):
    """Each address and its role."""
    return {each.address: each.role for each in found.people}


def wanted(parish, *sources, **more):
    """Whom a rule puts in its group."""
    return people(rule(*sources, **more), Config(), parish)


# ---- Who should be in it -----------------------------------------------------


def test_a_ministry_brings_everybody_and_its_leaders_as_owners(four):
    """With every address. Who has none isn't there, and is named by number."""
    found = wanted(four, {"type": "ministries", "ministries": [LECTORS]})
    assert roles(found) == {
        "ann@example.org": "OWNER",
        "ann@staff.example.org": "OWNER",
        "bob@example.org": "MEMBER",
    }
    assert found.people[0].names == ("Ann Example",)
    assert found.without == (3,) and found.unreadable == ()


def test_a_leaders_workgroup_makes_owners(four):
    """Also of those who aren't in the workgroup itself."""
    source = {"type": "workgroup", "workgroup": COUNCIL, "leaders": [CHAIRS]}
    assert roles(wanted(four, source)) == {
        "ann@example.org": "OWNER",
        "ann@staff.example.org": "OWNER",
        "bob@example.org": "MEMBER",
        "dee@example.org": "MEMBER",
    }
    alone = {"type": "workgroup", "leaders": [CHAIRS]}
    assert set(roles(wanted(four, alone)).values()) == {"OWNER"}


@pytest.mark.parametrize(
    "owners, first, second",
    [
        ("everyone", "OWNER", "OWNER"),
        ("by_domain", "MEMBER", "OWNER"),
        ("nobody", "MEMBER", "MEMBER"),
    ],
)
def test_leaders_alone(four, owners, first, second):
    """Each address by its own domain, if that decides."""
    domains = ["Staff.Example.org"] if owners == "by_domain" else []
    source = {
        "type": "leaders",
        "ministries": [LECTORS, USHERS],
        "owners": owners,
        "domains": domains,
    }
    assert roles(wanted(four, source)) == {
        "ann@example.org": first,
        "ann@staff.example.org": second,
    }


def test_a_domain_decides_only_for_those_whom_its_source_brings():
    """Gus leads another ministry, which brings him as a plain member."""
    found = wanted(
        parish(
            [member(1, "Ann", "ann@example.org"), member(2, "Gus", "gus@example.org")],
            {LECTORS: [(1, "Staff")], USHERS: [(2, "Member")]},
        ),
        {
            "type": "leaders",
            "ministries": [LECTORS],
            "owners": "by_domain",
            "domains": ["example.org"],
        },
        {"type": "ministries", "ministries": [USHERS]},
    )
    assert roles(found) == {"ann@example.org": "OWNER", "gus@example.org": "MEMBER"}


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"member_roles": ["Greeter"]}, {"dee@example.org": "MEMBER"}),
        ({"owner_roles": ["Greeter"]}, {"dee@example.org": "OWNER"}),
        # One of the module's leader roles makes an owner among the members' too.
        (
            {"member_roles": ["Chairperson"]},
            {"ann@example.org": "OWNER", "ann@staff.example.org": "OWNER"},
        ),
        # In any case, and whatever spaces are around it.
        ({"member_roles": ["greeter"]}, {"dee@example.org": "MEMBER"}),
        ({"owner_roles": ["GREETER "]}, {"dee@example.org": "OWNER"}),
        ({"member_roles": ["Usher"]}, {}),
    ],
)
def test_roles_choose(four, fields, expected):
    source = {"type": "roles", "ministries": [LECTORS, USHERS], **fields}
    assert roles(wanted(four, source)) == expected


@pytest.mark.parametrize("typed, stored", [("chairperson", " Chairperson"), ("A", "a")])
def test_a_leader_role_in_another_case_is_the_same(typed, stored):
    """Else a group of leaders alone would be emptied."""
    found = parish([member(1, "Ann", "ann@example.org")], {LECTORS: [(1, stored)]})
    config = Config(leader_roles=[typed])
    for source in (
        {"type": "ministries"},
        {"type": "leaders"},
        {"type": "roles", "member_roles": [stored]},
    ):
        chosen = rule({**source, "ministries": [LECTORS]})
        assert roles(people(chosen, config, found)) == {"ann@example.org": "OWNER"}


def test_a_source_that_brings_nobody_is_named(four):
    """By its place in the form, so that it is known before anybody is removed.
    One whose people have no address did bring them."""
    found = wanted(
        four,
        {"type": "ministries", "ministries": [LECTORS]},
        {"type": "leaders", "ministries": [USHERS]},
        {"type": "workgroup", "workgroup": COUNCIL},
        {"type": "roles", "ministries": [LECTORS], "member_roles": ["Usher"]},
    )
    assert found.barren == (2, 4)
    cal = parish([member(3, "Cal", None)], {LECTORS: [(3, "Member")]})
    found = wanted(cal, {"type": "ministries", "ministries": [LECTORS]})
    assert found.barren == () and found.without == (3,) and found.people == ()


def test_all_sources_together(four):
    """Who is an owner by any of them is one. The addresses typed in are last,
    and they have no name."""
    found = wanted(
        four,
        {"type": "workgroup", "workgroup": COUNCIL},
        {"type": "roles", "ministries": [USHERS], "owner_roles": ["Greeter"]},
        members=["office@example.org", "dee@example.org"],
        owners=["bob@example.org"],
    )
    assert found.people == (
        Person("bob@example.org", True, ("Bob Example",)),
        Person("dee@example.org", True, ("Dee Example",)),
        Person("office@example.org", False),
    )


def test_two_roles_in_one_ministry():
    """Either counts, in any order. Today's tool knows only the last row."""
    one = [member(1, "Ann", "ann@example.org")]
    for rows in (("Chairperson", "Member"), ("Member", "Chairperson")):
        found = parish(one, {LECTORS: [(1, role) for role in rows]})
        source = {"type": "ministries", "ministries": [LECTORS]}
        assert roles(wanted(found, source)) == {"ann@example.org": "OWNER"}


def test_an_address_of_two_people_has_both_names():
    """It is an owner's while one of them leads."""
    both = [member(n, name, "home@example.org") for n, name in ((1, "Ann"), (2, "Bob"))]
    found = parish(both, {LECTORS: [(1, "Member"), (2, "Staff")]})
    source = {"type": "ministries", "ministries": [LECTORS]}
    assert wanted(found, source).people == (
        Person("home@example.org", True, ("Ann Example", "Bob Example")),
    )


def test_what_is_no_address_is_told_by_the_persons_number():
    """Two with a comma between them. What can be read beside it counts."""
    odd = [
        member(1, "Ann", "a@example.org, b@example.org"),
        member(2, "Bob", "bob@example.org; bob at home"),
    ]
    found = parish(odd, {LECTORS: [(1, ""), (2, "")]})
    found = wanted(found, {"type": "ministries", "ministries": [LECTORS]})
    assert roles(found) == {"bob@example.org": "MEMBER"}
    assert found.unreadable == (1, 2) and found.without == (1,)


@pytest.mark.parametrize(
    "gone",
    [
        {"type": "ministries", "ministries": [LECTORS, 9]},
        {"type": "leaders", "ministries": [9]},
        {"type": "roles", "ministries": [9], "member_roles": ["Member"]},
        {"type": "workgroup", "workgroup": COUNCIL, "leaders": [9]},
        {"type": "workgroup", "workgroup": 9},
    ],
)
def test_a_roster_that_is_gone_is_never_an_empty_one(gone):
    """Nobody is named then, whatever the other sources bring."""
    found = parish(
        [member(1, "Ann", "ann@example.org")],
        {LECTORS: [(1, "Staff")]},
        {COUNCIL: [(1, "")]},
        missing=[9],
    )
    with pytest.raises(MissingReference):
        wanted(found, {"type": "ministries", "ministries": [LECTORS]}, gone)


@pytest.mark.parametrize(
    "one, other, same",
    [
        ("Pat@Example.org", "pat@example.org", True),
        ("p.at+choir@gmail.com", "pat@gmail.com", True),
        ("p.at@example.org", "pat@example.org", False),
        ("pat+choir@example.org", "pat@example.org", False),
        ("pat+choir@school.example", "pat@school.example", True),  # Google serves it
        ("p.at@school.example", "pat@school.example", False),
        ("pat@googlemail.com", "pat@gmail.com", False),
        ("p.at@googlemail.com", "pat@googlemail.com", False),  # it isn't listed
    ],
)
def test_when_two_addresses_are_one(one, other, same):
    """As today."""
    mail = mail_domains(Config(mail_domains=["Gmail.com", "school.example"]))
    found = [addresses.comparable(each, mail) for each in (one, other)]
    assert (found[0] == found[1]) is same


@pytest.mark.parametrize("domain", ["gmail.com", "googlemail.com"])
def test_dots_dont_count_at_either_of_googles_own_domains(domain):
    """Both are in the list as the module starts. A dot would else remove
    somebody and add them again, every night."""
    mail = mail_domains(Config())
    found = {
        addresses.comparable(f"{each}@{domain}", mail)
        for each in ("p.a.t", "pat", "P.at+choir")
    }
    assert found == {f"pat@{domain}"}


# ---- What to change ----------------------------------------------------------


def brought(**people):
    """People by the part before the @, and whether each is an owner."""
    return SimpleNamespace(
        people=tuple(Person(f"{name}@example.org", own) for name, own in people.items())
    )


def entry(name, role="MEMBER", number=None):
    """One member of the group."""
    return Entry(number or f"id-{name}", f"{name}@example.org", role)


def done(plan):
    """What is done to whom, in order."""
    return [(change.what, change.address.split("@")[0]) for change in plan.changes]


def test_adds_removes_and_sets_roles():
    """Removals first: an old address of somebody must be gone before Google
    takes their new one. Who is as they should be isn't named."""
    plan = compare(
        brought(ann=True, bob=False, cal=True, dee=False),
        [entry("bob", "OWNER"), entry("cal"), entry("dee"), entry("old")],
        MAIL,
        {"ann@example.org": None},
    )
    assert done(plan) == [
        (What.REMOVE, "old"),
        (What.OWNER, "cal"),
        (What.MEMBER, "bob"),
        (What.ADD, "ann"),
    ]
    assert plan.changes[0].entry.id == "id-old" and plan.changes[0].person is None
    assert plan.changes[3].entry is None and plan.changes[3].person.owner


def test_a_manager_becomes_what_the_rule_says():
    """Google's role between the two, as today."""
    plan = compare(
        brought(ann=True, bob=False),
        [entry("ann", "MANAGER"), entry("bob", "MANAGER")],
        MAIL,
        {},
    )
    assert done(plan) == [(What.OWNER, "ann"), (What.MEMBER, "bob")]


def test_google_is_asked_about_whom_no_text_finds():
    """It lists each under one address only. Its answer is taken by the member's
    ID, or else by the address."""
    people = brought(ann=False, bob=True, cal=False, dee=False)
    entries = [entry("ann"), entry("robert"), entry("calvin")]
    asked = unmatched(people, entries, MAIL)
    assert asked == ["bob@example.org", "cal@example.org", "dee@example.org"]
    answers = {
        "bob@example.org": Entry("id-robert", "anything@example.org"),
        "cal@example.org": Entry("another", "Calvin@example.org"),
        "dee@example.org": None,
    }
    plan = compare(people, entries, MAIL, answers)
    assert done(plan) == [(What.OWNER, "bob"), (What.ADD, "dee")]


def test_two_without_an_id_are_not_one_member():
    """Google says that home@ is Ann's, and gives no ID. Else the stranger would
    be made an owner in her place, and she be removed."""
    entries = [Entry("", "ann@example.org"), Entry("", "stranger@example.org")]
    answers = {"home@example.org": Entry("", "ann@example.org")}
    for order in (entries, entries[::-1]):
        plan = compare(brought(home=True), order, MAIL, answers)
        assert done(plan) == [(What.REMOVE, "stranger"), (What.OWNER, "home")]
        assert plan.changes[1].entry.address == "ann@example.org"


def test_of_two_with_one_id_the_first_counts():
    """As today."""
    entries = [entry("ann", number="7"), entry("old", number="7")]
    answers = {"home@example.org": Entry("7", "")}
    plan = compare(brought(home=True), entries, MAIL, answers)
    assert done(plan) == [(What.REMOVE, "old"), (What.OWNER, "home")]
    assert plan.changes[1].entry is entries[0]


def test_an_entry_in_another_case_has_the_same_role():
    """Else each run would set a role that is set."""
    entries = [entry("ann", "owner"), entry("bob", "Member")]
    assert compare(brought(ann=True, bob=False), entries, MAIL, {}) == Plan()
    plan = compare(brought(ann=False, bob=True), entries, MAIL, {})
    assert done(plan) == [(What.OWNER, "bob"), (What.MEMBER, "ann")]


def test_no_answer_is_never_taken_for_nobody():
    """Else she would be added, and her other address removed."""
    with pytest.raises(KeyError):
        compare(brought(ann=False), [entry("anna")], MAIL, {})


def test_two_addresses_of_one_member_are_one_person():
    """An owner if either is, with all names, and never removed."""
    people = SimpleNamespace(
        people=(
            Person("ann@example.org", False, ("Ann",)),
            Person("home@example.org", True, ("Ann", "Bob")),
        )
    )
    answers = {"home@example.org": entry("ann")}
    (change,) = compare(people, [entry("ann")], MAIL, answers).changes
    assert change.what is What.OWNER
    assert change.person == Person("ann@example.org", True, ("Ann", "Bob"))


def test_of_two_that_are_one_person_the_first_stays():
    """As today."""
    entries = [Entry("1", "pat@gmail.com"), Entry("2", "p.at@gmail.com")]
    people = SimpleNamespace(people=(Person("pat+x@gmail.com", False),))
    (change,) = compare(people, entries, MAIL, {}).changes
    assert (change.what, change.entry.id) == (What.REMOVE, "2")


def test_a_member_without_an_address_is_left():
    """Such as everybody in the organization together. Today's tool would end
    with a fault of its own."""
    everybody = Entry("C01", "")
    assert compare(brought(), [everybody], MAIL, {}) == Plan((), (everybody,))


# ---- The same as today's tool ------------------------------------------------

ROLES = ["Chairperson", "Staff", "Member", "Greeter", "", None]
DOMAINS = [
    "example.org",
    "staff.example.org",
    "gmail.com",
    "googlemail.com",
    "school.example",
]
MAIL_DOMAINS = ["gmail.com", "googlemail.com", "school.example"]


def made_up_address(rng, number):
    """One of a few that people share, one of their own, or none at all."""
    return rng.choice(
        [
            f"person{number}@{rng.choice(DOMAINS)}",
            f"Per.Son{number}+choir@{rng.choice(DOMAINS)}",
            f"per.son{number}@{rng.choice(DOMAINS)}",
            f"home{rng.randrange(3)}@example.org",
            f"a{number}@example.org, b{number}@example.org",
            f"person{number}",
        ]
    )


def made_up_parish(rng):
    """Members as both read them, and the rosters by ID. Nobody has two roles
    that count in one ministry: see ``test_two_roles_in_one_ministry``."""
    members = {}
    for number in range(1, rng.randrange(2, 9)):
        found = [made_up_address(rng, number) for _ in range(rng.choice([0, 1, 1, 3]))]
        members[number] = member(number, f"Person{number}", "; ".join(found) or None)
        members[number]["py emailAddresses"] = []
    terms = [
        ("2020-01-01", None),
        ("2020-01-01", "2027-01-03"),
        ("2020-01-01", "2027-01-02"),  # ended
        ("2027-01-03", None),  # begins tomorrow
        (None, None),
    ]
    ministries = {}
    full = rng.choice([0.6, 0.6, 0])
    for number in (1, 2, 3):
        rows = []
        for who in members:
            if rng.random() < full:
                start, end = rng.choice(terms[:2] if rng.random() < 0.7 else terms)
                role = rng.choice(ROLES)
                rows.append(
                    {
                        "py member duid": who,
                        "ministryRoleName": role,
                        "startDate": start,
                        "endDate": end,
                    }
                )
        ministries[number] = {
            "id": number,
            "name": f"Ministry {number}",
            "membership": rows,
        }
    names = {101: "Council", 102: "Council Ldr", 103: "Council Leader", 104: "Choir"}
    workgroups = {
        number: {
            "id": number,
            "name": name,
            "membership": [
                {"py member duid": who} for who in members if rng.random() < 0.4
            ],
        }
        for number, name in names.items()
    }
    return members, ministries, workgroups


def both_parishes(members, ministries, workgroups):
    """The same parish as today's tool and as Sync has it."""
    theirs = {number: dict(each) for number, each in members.items()}
    for each in theirs.values():
        del each["py emailAddresses"]
    make_member_friendly_names(theirs)
    link_member_ministries(theirs, ministries, today=TODAY)
    link_member_workgroups(theirs, workgroups)
    for each in members.values():
        del each["py emailAddresses"]
    ours = parish(
        members.values(),
        {
            number: [
                (row["py member duid"], row["ministryRoleName"] or "")
                for row in each["membership"]
                if ministry_membership_is_current(row, today=TODAY)
            ]
            for number, each in ministries.items()
        },
        {
            number: [(row["py member duid"], "") for row in each["membership"]]
            for number, each in workgroups.items()
        },
    )
    return SimpleNamespace(members=theirs), ours


def both_rules(rng):
    """One rule as each of them has it."""
    some = rng.sample([1, 2, 3], rng.randrange(1, 4))
    names = [f"Ministry {number}" for number in some]
    pattern = "|".join(f"^{name}$" for name in names)
    theirs, ours = {"selectors": []}, []
    if rng.random() < 0.5:
        theirs["ministries"] = tuple(names)
        ours.append({"type": "ministries", "ministries": some})
    if rng.random() < 0.5:
        theirs["workgroups"] = ("Council",)
        ours.append({"type": "workgroup", "workgroup": 101, "leaders": [102, 103]})
    if rng.random() < 0.3:
        theirs["workgroups"] = (*theirs.get("workgroups", ()), "Choir")
        ours.append({"type": "workgroup", "workgroup": 104})
    if rng.random() < 0.3:
        theirs["selectors"].append(Selector("ministry_chair", ministry_pattern=pattern))
        ours.append({"type": "leaders", "ministries": some})
    if rng.random() < 0.4:
        domains = rng.choice([(), ("staff.example.org",), ("example.org", "gmail.com")])
        theirs["selectors"].append(
            Selector(
                "all_ministry_chairs",
                ministry_pattern=pattern,
                staff_owner_domains=domains,
            )
        )
        ours.append(
            {
                "type": "leaders",
                "ministries": some,
                "owners": "by_domain" if domains else "nobody",
                "domains": list(domains),
            }
        )
    if rng.random() < 0.4:
        member_roles = rng.sample(["Member", "Greeter", "Staff"], rng.randrange(1, 3))
        owner_roles = rng.sample(["Greeter", "Member"], rng.randrange(0, 2))
        theirs["selectors"].append(
            Selector(
                "ministry_role",
                ministry_pattern=pattern,
                member_roles=tuple(member_roles),
                leader_roles=tuple(owner_roles),
            )
        )
        ours.append(
            {
                "type": "roles",
                "ministries": some,
                "member_roles": member_roles,
                "owner_roles": owner_roles,
            }
        )
    always = [f"{name}@example.org" for name in ("office", "home1", "person1")]
    members = rng.sample(always, rng.randrange(0, 3))
    owners = rng.sample(always, rng.randrange(0 if ours or members else 1, 3))
    theirs["static_members"] = tuple(
        [*map(StaticMember, members), *(StaticMember(each, True) for each in owners)]
    )
    theirs["selectors"] = tuple(theirs["selectors"])
    leaders = rng.choice([["Chairperson", "Staff"], ["Greeter"]])
    return (
        GroupSync("g1", (), **theirs),
        Rule(group="g1", sources=ours, members=members, owners=owners),
        Config(leader_roles=leaders, mail_domains=MAIL_DOMAINS),
    )


def made_up_group(rng, found):
    """Who is in the group now, and which other addresses Google knows some of
    them by."""
    entries, aliases = [], {}
    for index, person in enumerate(found):
        role = rng.choice(["OWNER", "MEMBER", "MANAGER"])
        number = f"id{index}"
        kind = rng.random()
        if kind < 0.4:
            entries.append({"id": number, "email": person.email, "role": role})
        elif kind < 0.6:
            listed = f"account{rng.randrange(4)}@example.org"
            same = [each for each in entries if each["email"] == listed]
            if not same:
                entries.append({"id": number, "email": listed, "role": role})
            aliases[person.email] = (same or entries[-1:])[0]
    for index in range(rng.randrange(3)):
        address = rng.choice([f"old{index}@example.org", "person1@gmail.com"])
        entries.append({"id": f"x{index}", "email": address, "role": "MEMBER"})
    if rng.random() < 0.3:
        # A group inside the group. office@ is sometimes always a member.
        address = rng.choice(["choir-group@example.org", "office@example.org"])
        if address not in {each["email"] for each in entries}:
            entries.append({"id": "g", "email": address, "role": "member"})
    for each in entries:  # as both see it: an alias is the same dictionary
        if rng.random() < 0.2:
            each["email"] = each["email"].upper()
        if rng.random() < 0.2:
            each["id"] = ""
        elif rng.random() < 0.1:
            each["id"] = rng.choice(entries)["id"]
    rng.shuffle(entries)
    return entries, aliases


SAME = {
    What.ADD: lambda change: ("add", change.person.role),
    What.REMOVE: lambda change: ("delete", None),
    What.OWNER: lambda change: ("change_role", "OWNER"),
    What.MEMBER: lambda change: ("change_role", "MEMBER"),
}


@pytest.mark.parametrize("seed", range(8))
def test_the_same_as_todays_tool(seed):
    """Over thousands of parishes: who should be in the group, with their names,
    and every change."""
    rng, seen = random.Random(seed), Counter()
    for _ in range(500):
        made = made_up_parish(rng)
        theirs, ours = both_parishes(*made)
        group, rule, config = both_rules(rng)
        mail = mail_domains(config)
        old = desired_members(
            theirs, group, mail, leader_roles=frozenset(config.leader_roles)
        )
        new = people(rule, config, ours)
        assert [(each.email, each.leader, tuple(each.names)) for each in old] == [
            (each.address, each.owner, each.names) for each in new.people
        ]
        raw, aliases = made_up_group(rng, old)
        actions = compute_actions(old, raw, mail, find_member=aliases.get)
        entries = [Entry(each["id"], each["email"], each["role"]) for each in raw]
        answers = {
            each: Entry(aliases[each]["id"], aliases[each]["email"])
            if each in aliases
            else None
            for each in unmatched(new, entries, mail)
        }
        plan = compare(new, entries, mail, answers)
        assert Counter(
            (
                each.action,
                each.role,
                each.email,
                each.group_member_id,
                tuple(each.desired.names) if each.desired else None,
            )
            for each in actions
        ) == Counter(
            (
                *SAME[each.what](each),
                each.address,
                (each.entry.id or each.entry.address) if each.entry else None,
                each.person.names if each.person else None,
            )
            for each in plan.changes
        )
        seen.update(each.what for each in plan.changes)
        seen["alias"] += any(answers.values())
        seen["shared"] += any(len(each.names) > 1 for each in new.people)
        seen["unreadable"] += bool(new.unreadable)
        seen["nobody"] += not new.people
        ids = [each.id for each in entries]
        seen["no ID"] += "" in ids
        seen["one ID twice"] += any(ids.count(each) > 1 for each in ids if each)
        seen["alias without an ID"] += any(
            each is not None and not each.id for each in answers.values()
        )
        seen["capitals"] += any(each.address.isupper() for each in entries)
        seen["group"] += "g" in ids
        seen["googlemail"] += any("googlemail" in each.address for each in new.people)
    # Else the two would agree about nothing much.
    for each in [*What, "alias", "shared", "unreadable", "nobody"]:
        assert seen[each] > 10, each
    for each in ["no ID", "one ID twice", "alias without an ID", "capitals"]:
        assert seen[each] > 10, each
    assert seen["group"] > 10 and seen["googlemail"] > 10


@pytest.mark.parametrize(
    "start, end, counts",
    [
        ("2020-01-01", None, True),
        ("2027-01-02", None, True),  # begins today
        ("2027-01-03", None, False),  # begins tomorrow
        ("2020-01-01", "2027-01-03", True),  # ends tomorrow
        ("2020-01-01", "2027-01-02", False),  # ends today: the last day was yesterday
        ("2020-01-01", "2027-01-01", False),  # ended yesterday
        (None, "2027-01-03", True),
        (None, None, False),
    ],
)
def test_when_a_term_counts(start, end, counts):
    """On January 2, 2027, written down here: both sides ask the same filter, so
    that they agree says nothing of it."""
    ann = {**member(1, "Ann", "ann@example.org"), "py emailAddresses": []}
    row = {
        "py member duid": 1,
        "ministryRoleName": "Staff",
        "startDate": start,
        "endDate": end,
    }
    ministry = {"id": 1, "name": "Ministry 1", "membership": [row]}
    theirs, ours = both_parishes({1: data.Member(ann)}, {1: ministry}, {})
    expected = ["ann@example.org"] if counts else []
    old = desired_members(theirs, GroupSync("g1", (), ministries=("Ministry 1",)))
    assert [each.email for each in old] == expected
    new = wanted(ours, {"type": "ministries", "ministries": [1]})
    assert [each.address for each in new.people] == expected
    assert new.barren == (() if counts else (1,))
