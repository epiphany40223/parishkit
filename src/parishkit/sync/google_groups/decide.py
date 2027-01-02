"""Who should be in a group, and what to change.

Nothing here asks a service or changes anything, so a Preview and a real run
decide the same::

    wanted = people(rule, config, parish)
    answers = {each: ... for each in unmatched(wanted, entries, mail)}  # ask Google
    plan = compare(wanted, entries, mail, answers)

The rules are those of ``pk-sync-ps-to-ggroup``, which a test compares with
these over thousands of made-up parishes. The module's spec lists the few
differences.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum

from parishkit.sync.modules.domains import plain
from parishkit.sync.parishsoft.data import Member, Parish, Row

from . import addresses
from .manifest import (
    Config,
    LeaderSource,
    MinistrySource,
    RoleSource,
    Rule,
    Source,
    WorkgroupSource,
    comparable_role,
)

OWNER, MEMBER = "OWNER", "MEMBER"  # as Google calls them


# ---- Who should be in it -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class Person:
    """One address that should be in the group. ``names`` are those of whom it
    belongs to: none for one that is always in, several for a shared one."""

    address: str
    owner: bool
    names: tuple[str, ...] = ()

    @property
    def role(self) -> str:
        """Their role, as Google calls it."""
        return OWNER if self.owner else MEMBER


@dataclass(frozen=True, slots=True)
class People:
    """Who should be in the group: each person once, however their addresses
    are written. ``unreadable`` are the ParishSoft numbers of those who have
    something in their record that is no address, and ``without`` of those who
    have no address that can be used. ``barren`` are the sources that brought
    nobody, by their place in the form: the first is 1. Each may be as it should,
    or a role that nobody has, so it is said before its people are removed."""

    people: tuple[Person, ...] = ()
    unreadable: tuple[int, ...] = ()
    without: tuple[int, ...] = ()
    barren: tuple[int, ...] = ()


@dataclass(slots=True)
class Standing:
    """What the sources say of one member so far. An address at ``domains``
    is an owner's, even if the member isn't one by any source."""

    member: Member
    owner: bool = False
    domains: set[str] = field(default_factory=set)


def people(rule: Rule, config: Config, parish: Parish) -> People:
    """Who should be in the rule's group, all its sources together: whom any
    brings is in, and who is an owner by any is one.

    A roster that is gone or can't be used raises (``Parish``), and nothing is
    returned: without it, those whom only it brings would be removed.
    """
    found: dict[int, Standing] = {}
    leader_roles = comparable_roles(config.leader_roles)
    barren = []
    for place, source in enumerate(rule.sources, 1):
        rows = list(brought(source, leader_roles, parish))
        if not rows:
            barren.append(place)
        for row, owner in rows:
            number = int(row.person["memberDUID"])
            standing = found.setdefault(number, Standing(row.person))
            standing.owner = standing.owner or owner
            if isinstance(source, LeaderSource):
                standing.domains.update(map(plain, source.domains))
    mail = mail_domains(config)
    merged: dict[str, Person] = {}
    unreadable, without = [], []
    for number in sorted(found):
        standing = found[number]
        name = standing.member["py friendly name FL"]
        good, bad = addresses.of(standing.member)
        if bad:
            unreadable.append(number)
        if not good:
            without.append(number)
        for address in good:
            owner = standing.owner or addresses.domain_of(address) in standing.domains
            merge(merged, Person(address, owner, (name,) if name else ()), mail)
    for listed, owner in ((rule.members, False), (rule.owners, True)):
        for address in listed:
            merge(merged, Person(address, owner), mail)
    return People(
        tuple(merged.values()), tuple(unreadable), tuple(without), tuple(barren)
    )


def comparable_roles(roles: Iterable[str]) -> frozenset[str]:
    """Roles in the form in which they are compared (``comparable_role``)."""
    return frozenset(map(comparable_role, roles))


def brought(
    source: Source, leader_roles: Collection[str], parish: Parish
) -> Iterable[tuple[Row, bool]]:
    """Each row of its rosters that ``source`` brings, and whether it makes an
    owner. A member with two roles in a ministry has two rows, and either
    counts. ``leader_roles`` are ``comparable_roles``."""
    if isinstance(source, WorkgroupSource):
        if source.workgroup is not None:
            for row in parish.member_workgroups[source.workgroup].rows:
                yield row, False
        for number in source.leaders:
            for row in parish.member_workgroups[number].rows:
                yield row, True
        return
    owners = members = frozenset()
    if isinstance(source, RoleSource):
        owners = comparable_roles(source.owner_roles)
        members = comparable_roles(source.member_roles)
    for number in source.ministries:
        for row in parish.ministries[number].rows:
            role = comparable_role(row.role)
            leads = role in leader_roles
            match source:
                case MinistrySource():
                    yield row, leads
                case LeaderSource():
                    if leads:
                        yield row, source.owners == "everyone"
                case RoleSource():
                    if role in owners:
                        yield row, True
                    elif role in members:
                        yield row, leads
                case _:
                    raise TypeError(f"A source of no known type: {type(source)}.")


def merge(found: dict[str, Person], person: Person, mail: Collection[str]) -> None:
    """Add a person, or what is new of one who is there already."""
    key = addresses.comparable(person.address, mail)
    before = found.get(key)
    found[key] = together([before, person]) if before else person


def together(same: Sequence[Person]) -> Person:
    """Several addresses that are one person at Google: an owner if any is, with
    all their names, under the first address."""
    names = dict.fromkeys(name for each in same for name in each.names)
    return Person(same[0].address, any(each.owner for each in same), tuple(names))


def mail_domains(config: Config) -> frozenset[str]:
    """The domains at which ``addresses.comparable`` drops what Google ignores."""
    return frozenset(map(plain, config.mail_domains))


# ---- What to change ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entry:
    """One member of the group at Google. ``address`` is "" where Google gives
    none, as for everybody in the organization together, and so is ``id``."""

    id: str
    address: str
    role: str = MEMBER


class What(Enum):
    """What is done to one member, in the order in which it is done: an old
    address of somebody must be gone before Google takes their new one."""

    REMOVE = "remove"
    OWNER = "make an owner"
    MEMBER = "make a member"
    ADD = "add"


@dataclass(frozen=True, slots=True)
class Change:
    """One change. ``entry`` is the member it is done to, which one who is
    added doesn't have, and ``person`` who they are, which Sync doesn't know of
    one who is removed."""

    what: What
    address: str
    entry: Entry | None = None
    person: Person | None = None


@dataclass(frozen=True, slots=True)
class Plan:
    """What to change in one group, in order. ``untouched`` are the members
    without an address: Sync can't tell who they are, so it leaves them."""

    changes: tuple[Change, ...] = ()
    untouched: tuple[Entry, ...] = ()


def unmatched(
    wanted: People, entries: Sequence[Entry], mail: Collection[str]
) -> list[str]:
    """The addresses that no member has by its text. Google lists each member
    under one address only, so these may be another one of somebody who is in
    the group: Google must be asked about each (``compare``)."""
    known = by_address(entries, mail)
    return [
        person.address
        for person in wanted.people
        if addresses.comparable(person.address, mail) not in known
    ]


def compare(
    wanted: People,
    entries: Sequence[Entry],
    mail: Collection[str],
    answers: Mapping[str, Entry | None],
) -> Plan:
    """What to change so that the group has whom it should.

    ``answers`` has what Google said of each ``unmatched`` address: the member
    that it belongs to, or ``None`` if it said that none has it. One that
    Google didn't answer about raises ``KeyError``, as it would be taken for
    somebody who isn't there.
    """
    known = by_address(entries, mail)
    numbers: dict[str, int] = {}
    for index, entry in enumerate(entries):
        if entry.id:  # else any two without one would be the same member
            numbers.setdefault(entry.id, index)
    matched: dict[int, list[Person]] = {}
    changes = []
    for person in wanted.people:
        key = addresses.comparable(person.address, mail)
        index = known.get(key)
        if index is None and (said := answers[person.address]) is not None:
            index = numbers.get(said.id)
            if index is None and said.address:
                index = known.get(addresses.comparable(said.address, mail))
        if index is None:
            changes.append(Change(What.ADD, person.address, person=person))
        else:
            matched.setdefault(index, []).append(person)
    for index, same in matched.items():
        entry, person = entries[index], together(same)
        if entry.role.upper() != person.role:
            what = What.OWNER if person.owner else What.MEMBER
            changes.append(Change(what, person.address, entry, person))
    untouched = []
    for index, entry in enumerate(entries):
        if not entry.address and index not in matched:
            untouched.append(entry)
        elif index not in matched:
            changes.append(Change(What.REMOVE, entry.address, entry))
    order = list(What)
    changes.sort(key=lambda change: order.index(change.what))
    return Plan(tuple(changes), tuple(untouched))


def by_address(entries: Sequence[Entry], mail: Collection[str]) -> dict[str, int]:
    """Where each address stands in ``entries``. Of two that are the same
    person the first is kept, and the other is removed."""
    found: dict[str, int] = {}
    for index, entry in enumerate(entries):
        if entry.address:
            found.setdefault(addresses.comparable(entry.address, mail), index)
    return found


# ---- The limits --------------------------------------------------------------
#
# TODO(#2220): how many people one run may remove before it stops and asks, and
# what a rule may do when it first meets its group. Both wait for the
# Administrator's answers (spec, "Limits"). They belong here: functions that take
# the plans of all groups and say which of them may be carried out. Until they are
# here nothing may use ``compare``, and a test fails if anything does. With them
# comes a type that they alone make, and that a job needs to carry out a plan.
