"""The families, members and rosters that the ParishSoft download makes for
other modules, as the dataset ``parishsoft.core`` (ParishSoft download spec;
#2219).

The download calls ``make``. A module that ``consumes`` the dataset gets it
back with ``load``, and reads it in no other way::

    parish = load(ctx)
    changed = 0
    for group, rules in by_group(ctx.config.rules):
        try:
            rosters = [parish.ministries[rule.ministry] for rule in rules]
        except MissingReference:
            continue  # gone or unusable: the step fails for it in the end
        except NotLoaded:
            changed += 1
            continue
        ...  # only now compare the group with all of them
    return " ".join(["Updated the groups.", *left_alone(changed)])

* **One rule that can't be used leaves its whole target alone:** the group, the
  list or the sheet that it fills. Compared with the other rules' people alone,
  everyone whom only that rule brings would be removed (modules spec, Missing
  references). So look up all of a target's rosters before its first change.
* **People are as the shared code has them** (``parishkit.parishsoft``): a
  member is a dict with ParishSoft's own names and the links ``"py family"``
  and ``"py contactInfo"``, so its helpers for addresses, phones and names
  work. Only active people are here.
* **Only what Sync uses is kept.** To ask for anything else, with ``.get()``
  or ``in`` too, raises ``KeyError`` and never reads as empty. A module that
  needs more adds it to ``Member.KEPT`` or ``Family.KEPT``. So don't turn a
  record into a plain dict with ``dict(member)`` or ``{**member}``: what isn't
  kept reads as empty there. ``member.copy()`` and ``member | {...}`` are fine.
* **Rosters go by ID**, each with every row. People don't have the shared
  code's ``"py ministries"`` and ``"py workgroups"``: those go by name, which
  two ministries may share, and hold only the rosters that were loaded.
* **A roster that can't be used is never an empty one.** One that is gone
  raises ``MissingReference``, and so does one that names nobody, or few, whom
  ParishSoft's own lists have (``Unusable``, which is one). One that this
  download wasn't asked for raises ``NotLoaded``, if the module's settings were
  saved after it was asked. Otherwise it is a mistake in Sync, which ends the
  step (``Overlooked``). Nothing lists the rosters there
  are, as it would leave out those that weren't loaded.
"""

import datetime as dt
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, NamedTuple, Self

from django.db import DatabaseError
from django.utils import timezone

from parishkit.parishsoft import (
    ParishSoftClient,
    ParishSoftData,
    RosterChoice,
    family_is_active,
    link_families_and_members,
    load_families_and_members,
    make_member_friendly_names,
    member_email_addresses,
    member_is_active,
    ministry_membership_is_current,
    normalize_dates,
    normalize_member_email,
)
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs.context import Context, StepFailed
from parishkit.sync.jobs.datasets import Writer
from parishkit.sync.jobs.missing import MissingReference
from parishkit.sync.jobs.wanted import Wanted
from parishkit.sync.modules import lookups
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use, numbered
from parishkit.sync.secrets import slots

LOGGER = logging.getLogger(__name__)
DATASET = "parishsoft.core"
COLLECTIONS = (
    "asked",
    "families",
    "members",
    "organization",
    "rosters",
    "rows",
    "settings",
)
# What ParishSoft must give of a ministry's rows. Without the dates no term
# counts, and without the role nobody leads anything.
TERM = frozenset({"startDate", "endDate", "ministryRoleName"})
# So many rows, and more than this share of all, may not name people whom
# ParishSoft doesn't list. Nor may so many people, if the rows name nobody else:
# those of one roster make it ``Unusable``, and those of a whole kind or of all
# rosters end the download.
# A real parish had 2 such rows in 17,400, each alone in its roster.
UNKNOWN_ROWS, UNKNOWN_SHARE = 10, 0.10
UNKNOWN_PEOPLE = 3
# A roster is ``MostlyUnusable`` with ``UNKNOWN_ROWS``, if they are more than this
# share of its own.
ROSTER_SHARE = 0.5
MINISTRY, MEMBER_WORKGROUP, FAMILY_WORKGROUP = (
    "ps_ministry",
    "ps_member_workgroup",
    "ps_family_workgroup",
)


# ---- People ------------------------------------------------------------------


class Record(dict):
    """A person's or a family's data. A name that isn't in ``KEPT`` or
    ``LINKS`` is a mistake in the module, however it is asked for."""

    # What is stored, by ParishSoft's names, and what ``load`` adds.
    KEPT: ClassVar[frozenset[str]] = frozenset()
    LINKS: ClassVar[frozenset[str]] = frozenset()

    def _check(self, name: str) -> None:
        """Refuse a name that would read as empty."""
        if name not in self.KEPT and name not in self.LINKS:
            raise KeyError(f"Sync doesn't keep {name!r} of ParishSoft's data.")

    def __getitem__(self, name: str) -> Any:
        """One value. As of any dict, one that ParishSoft left out raises."""
        self._check(name)
        return super().__getitem__(name)

    def get(self, name: str, default: Any = None) -> Any:
        """One value, or ``default`` if ParishSoft left it out."""
        self._check(name)
        return super().get(name, default)

    def __contains__(self, name: object) -> bool:
        """Whether ParishSoft gave it."""
        self._check(name)
        return super().__contains__(name)

    def pop(self, name: str, *default: Any) -> Any:
        """One value, which is taken out."""
        self._check(name)
        return super().pop(name, *default)

    def setdefault(self, name: str, default: Any = None) -> Any:
        """One value, or ``default``, which is then put in."""
        self._check(name)
        return super().setdefault(name, default)

    def copy(self) -> Self:
        """A record of the same kind."""
        return type(self)(super().copy())

    def __or__(self, other: dict[str, Any]) -> Self:
        """The same with more or other values."""
        return type(self)(super().__or__(other))

    def __ror__(self, other: dict[str, Any]) -> Self:
        """The same, where the plain dict comes first."""
        return type(self)(super().__ror__(other))

    def __repr__(self) -> str:
        """Without a person's data, as this may end up in a log."""
        return f"<{type(self).__name__}>"


class Contact(Record):
    """What is kept of a member's contact record."""

    KEPT = frozenset({"nickName"})


class Member(Record):
    """A member."""

    KEPT = frozenset(
        {
            "memberDUID",
            "familyDUID",
            "firstName",
            "lastName",
            "memberStatus",
            "emailAddress",
            "mobilePhone",
            "homePhone",
            "birthdate",
            "family_PublishEMail",
            "family_PublishPhone",
        }
    )
    LINKS = frozenset(
        {
            "py contactInfo",
            "py emailAddresses",
            "py family",
            "py friendly name FL",
            "py friendly name LF",
        }
    )


class Family(Record):
    """A family."""

    KEPT = frozenset(
        {
            "familyDUID",
            "primaryAddress1",
            "primaryAddress2",
            "primaryCity",
            "primaryState",
            "primaryPostalCode",
        }
    )
    LINKS = frozenset({"py members"})


# ---- Rosters -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """One row of a roster: a member, or a family in a family workgroup. A
    member with two roles in one ministry has two. Only a ministry's rows have
    a role, which may be empty there too."""

    person: Member | Family
    role: str = ""


@dataclass(frozen=True, slots=True)
class Roster:
    """A ministry or a workgroup. Without rows, nobody active is in it."""

    id: int
    name: str
    rows: tuple[Row, ...]


class Unusable(MissingReference):
    """The roster is there, and names several people of whom ParishSoft's own
    lists have none. Without them it would be empty, and a module would remove
    everyone from what it fills. So it is as good as gone: a job leaves the rule
    and its target alone, and the step fails for it in the end."""

    what = (
        "can't be used: none of the people on it are among ParishSoft's active people"
    )
    why = f"{what}. What it fills was left alone"


class MostlyUnusable(Unusable):
    """The same where ParishSoft's lists have a few of the people, and a module
    would remove all the others."""

    what = (
        "can't be used: most of the people on it aren't among ParishSoft's active "
        "people"
    )
    why = f"{what}. What it fills was left alone"


class NotLoaded(StepFailed):
    """This download wasn't asked for the roster, as no setting used it when
    the download began. So it can't say who is in it, nor whether there is one.

    That is nobody's fault if the rule was saved since. A job catches it around
    the whole rule, leaves the rule alone in this run and says so
    (``left_alone``). Uncaught, it ends the step.
    """

    def __init__(self, kind: str, entity_id: int):
        entity = numbered(Use(kind, entity_id))
        super().__init__(
            f"{entity} wasn't part of this run's ParishSoft download. It was chosen "
            "while the data was loaded. The next run has it."
        )


class Overlooked(StepFailed):
    """The roster wasn't loaded although the settings that the download went by
    are the job's own. That is a mistake in Sync, and it would be so in every
    run. So no job catches it: it isn't ``NotLoaded``, for which a rule is left
    alone until the next run."""

    def __init__(self, kind: str, entity_id: int):
        entity = numbered(Use(kind, entity_id))
        super().__init__(
            f"{entity} wasn't part of this run's ParishSoft download, although this "
            "job needs it. This is a mistake in Sync."
        )


def left_alone(rules: int) -> list[str]:
    """What a job's summary says of the rules that met ``NotLoaded``, or nothing
    if there were none."""
    if not rules:
        return []
    if rules == 1:
        return [
            "1 rule was changed while the ParishSoft data was loaded. It is used "
            "from the next run on, and until then what it fills stays as it is."
        ]
    return [
        f"{rules} rules were changed while the ParishSoft data was loaded. They "
        "are used from the next run on, and until then what they fill stays as it is."
    ]


class Rosters:
    """The rosters of one kind, by ID. It has no list of them: see above."""

    __iter__ = None

    def __init__(
        self,
        kind: str,
        asked: Iterable[int],
        found: Mapping[int, Roster],
        unusable: Mapping[int, str],
        newer: bool,
    ):
        self._newer = newer  # the job's settings, than those the download had
        self._unusable = unusable  # by ID: "all" or "most", who is unknown
        self._kind = kind
        self._asked = frozenset(asked)
        self._found = found

    def __contains__(self, entity_id: int) -> bool:
        """Whether there is one in ParishSoft, usable or not. That one is gone
        fails nothing here, but ``NotLoaded`` or ``Overlooked`` is raised as
        elsewhere."""
        if type(entity_id) is not int:
            raise TypeError("A ParishSoft ID is a whole number.")
        if entity_id not in self._asked:
            kind_of = NotLoaded if self._newer else Overlooked
            raise kind_of(self._kind, entity_id)
        return entity_id in self._found

    def __getitem__(self, entity_id: int) -> Roster:
        """The roster, or one of the errors above, or ``MissingReference``."""
        if entity_id not in self:
            raise MissingReference(self._kind, entity_id)
        if how := self._unusable.get(entity_id):
            kind_of = Unusable if how == "all" else MostlyUnusable
            raise kind_of(self._kind, entity_id)
        return self._found[entity_id]

    def get(self, entity_id: int, default: object = None) -> Roster:
        """The same. ``default`` is never used: what is gone isn't empty."""
        return self[entity_id]


@dataclass(frozen=True, slots=True)
class Parish:
    """All that the download made. ``members`` and ``families`` go by their
    numbers, which are ``memberDUID`` and ``familyDUID`` as whole numbers."""

    families: dict[int, Family]
    members: dict[int, Member]
    ministries: Rosters
    member_workgroups: Rosters
    family_workgroups: Rosters


# ---- Writing -----------------------------------------------------------------


@dataclass
class Counts:
    """What the download says in the log: how many active ``families``,
    ``members`` and ``rosters`` it kept, and of the rosters' rows, apart from who
    they are, the following. ``rows`` is all of them. ``unknown`` name somebody who
    isn't among ParishSoft's active people, ``former`` a member with another family
    than the member's own, and ``undated`` a ministry's member without any date.
    ``unusable`` are rosters, not rows (``Unusable``)."""

    rows: int = 0
    unknown: int = 0
    former: int = 0
    undated: int = 0
    unusable: int = 0
    families: int = 0
    members: int = 0
    rosters: int = 0


@dataclass
class Strangers:
    """Whom the rows of one roster, of one kind of them or of all name: how many
    rows there are, how many of them name somebody unknown, and who those are."""

    what: str
    rows: int = 0
    unknown: int = 0
    people: set[tuple[str, int]] = field(default_factory=set)

    def nobody_known(self) -> bool:
        """Whether several people are named, and none of them is known."""
        return self.unknown == self.rows and len(self.people) >= UNKNOWN_PEOPLE

    def mostly_unknown(self) -> bool:
        """Whether so many of one roster's rows name somebody unknown that those
        who are left are no roster."""
        return self.unknown >= UNKNOWN_ROWS and self.unknown > ROSTER_SHARE * self.rows

    def check(self) -> None:
        """End the step if these are so many that ParishSoft's lists can't
        belong together."""
        too_many = (
            self.unknown >= UNKNOWN_ROWS and self.unknown > UNKNOWN_SHARE * self.rows
        )
        if self.nobody_known() or too_many:
            raise StepFailed(
                f"ParishSoft's {self.what} name people or families whom its own "
                f"lists of active ones don't have: {self.unknown} of {self.rows} "
                "entries."
            )


class LoadFailed(Exception):
    """The load ended with ``error``, whose own words may hold anybody's data."""

    def __init__(self, error: Exception):
        super().__init__(type(error).__name__)
        self.error = error


def organization() -> int:
    """The number of the organization that is the parish's, as Settings has it. The
    step fails if nobody has confirmed one: the key may open another parish."""
    number = (
        CoreSettings.objects.filter(pk=1)
        .values_list("parishsoft_organization_id", flat=True)
        .first()
    )
    if number is None:
        raise StepFailed(
            "No ParishSoft organization is confirmed. Confirm it under Settings > "
            "ParishSoft."
        )
    return number


class Source(NamedTuple):
    """Whose data a download loads, and with what: the organization's number, and
    the mark of the key (``slots.version``)."""

    organization: int
    key: str


def source() -> Source:
    """What a download goes by now. Whoever loads asks before it reads the key: if
    that is changed in between, the mark is the older one, and the data isn't
    used."""
    return Source(organization(), slots.version(slots.CORE, "parishsoft"))


def make(
    ctx: Context,
    client: ParishSoftClient,
    *,
    source: Source,
    today: dt.date,
    progress: Callable[[str, int], None] | None = None,
) -> Counts:
    """Load from ParishSoft what the readers want (``ctx.wanted``), and write the
    dataset. This is the only way to make it, so that what is loaded and what
    ``store`` takes it for can't differ. ``today`` is the parish's day, by which
    the terms of a ministry count: the container's own clock may be a day ahead.

    Nothing is asked unless ``client`` loads the organization of the settings, and
    nothing is kept if that or the key was changed meanwhile. What ends the load is
    raised as ``LoadFailed``, but for a stop. What the shared code logs meanwhile is
    left out, as it quotes ParishSoft's answers.

    The names of what the settings refer to are stored too, and what is missing."""
    if client.config.organization_id != source.organization:
        raise ValueError("The client doesn't load the parish's own organization.")
    unchanged(source)
    rosters, asked = choice(ctx.wanted), timezone.now()
    try:
        with lookups.quiet():
            loaded = load_families_and_members(
                client,
                active_only=True,
                parishioners_only=False,
                rosters=rosters,
                today=today,
                rows_follow_member=True,
                progress=progress,
            )
    except Exception as error:
        raise LoadFailed(error) from None
    counts = store(ctx, loaded, today=today)
    try:
        store_names(ctx, loaded, source, asked)
    except DatabaseError:
        # The next run stores them. The data is what the other jobs wait for.
        ctx.log.warning("Sync couldn't store ParishSoft's names.", exc_info=True)
    unchanged(source)  # else the step fails, and nobody sees the dataset
    return counts


def store_names(
    ctx: Context, loaded: ParishSoftData, source: Source, asked: dt.datetime
) -> None:
    """Store what the ministries and workgroups are called now, and which are
    missing. Of a kind that no setting uses, no list was loaded."""
    for kind, listed in (
        (MINISTRY, loaded.ministry_types),
        (MEMBER_WORKGROUP, loaded.member_workgroups),
        (FAMILY_WORKGROUP, loaded.family_workgroups),
    ):
        if listed:
            found = {number: Found(each["name"]) for number, each in listed.items()}
            ctx.saw(
                kind,
                found,
                asked=asked,
                complete=True,
                check=lambda: unchanged(source),
            )


def unchanged(before: Source) -> None:
    """End the step if Settings or Credentials say something else by now."""
    if source() != before:
        raise StepFailed(
            "Sync's connection to ParishSoft was changed while the data was loaded, "
            "so the data wasn't used. The next run uses the new connection."
        )


def choice(wanted: Wanted) -> RosterChoice:
    """The rosters that the readers' settings name."""
    return RosterChoice(
        ministries=wanted.of(MINISTRY),
        member_workgroups=wanted.of(MEMBER_WORKGROUP),
        family_workgroups=wanted.of(FAMILY_WORKGROUP),
    )


def store(ctx: Context, data: ParishSoftData, *, today: dt.date) -> Counts:
    """Write the dataset from what ``make`` loaded for this day. Of a ministry,
    only the rows that count on it are kept.

    Whatever would make people vanish without a word ends the step instead. The
    rows that name somebody unknown are left out, as in today's tools, unless
    they are too many. A roster whose rows name hardly anybody else is
    ``Unusable``.
    """
    chosen = data.rosters
    if chosen is None:
        raise ValueError("The ParishSoft data was loaded without a choice of rosters.")
    complete(data.families.values(), Family.KEPT, "families")
    complete(data.members.values(), Member.KEPT, "members")
    if not any(map(member_email_addresses, data.members.values())):
        raise StepFailed("ParishSoft has no email address for any active member.")
    terms = [
        row
        for roster in data.ministry_type_memberships.values()
        for row in roster["membership"]
    ]
    if terms:
        complete(terms, TERM, "ministry rosters")
    check_load(data, today)

    counts, all_rows = Counts(), Strangers("ministries and workgroups")
    with ctx.datasets.write(DATASET, *COLLECTIONS) as out:
        out.add("organization", {"number": data.organization_id})
        for module, number in ctx.wanted.settings.items():
            out.add("settings", {"module": module, "number": number})
        # By the loader's own numbers: a record may have its ID as text.
        for number, family in data.families.items():
            out.add("families", {"id": number, "record": kept(family, Family.KEPT)})
        for number, member in data.members.items():
            record = kept(member, Member.KEPT)
            if isinstance(record.get("birthdate"), dt.date):
                record["birthdate"] = record["birthdate"].isoformat()
            contact = kept(member.get("py contactInfo") or {}, Contact.KEPT)
            out.add("members", {"id": number, "record": record, "contact": contact})
        for kind, what, asked, rosters in (
            (
                MINISTRY,
                "ministries",
                chosen.ministries,
                data.ministry_type_memberships,
            ),
            (
                MEMBER_WORKGROUP,
                "member workgroups",
                chosen.member_workgroups,
                data.member_workgroup_memberships,
            ),
            (
                FAMILY_WORKGROUP,
                "family workgroups",
                chosen.family_workgroups,
                data.family_workgroup_memberships,
            ),
        ):
            out.add("asked", {"kind": kind, "ids": sorted(asked)})
            seen = Strangers(what)
            for entity_id, roster in rosters.items():
                add_roster(out, data, kind, entity_id, roster, today, counts, seen)
            # A kind by itself too: among the many rows of ministries those of a
            # few workgroups wouldn't show, which would all be empty.
            seen.check()
            all_rows.rows += seen.rows
            all_rows.unknown += seen.unknown
            all_rows.people |= seen.people
        all_rows.check()
    counts.rows, counts.unknown = all_rows.rows, all_rows.unknown
    counts.families, counts.members = len(data.families), len(data.members)
    return counts


def check_load(data: ParishSoftData, today: dt.date) -> None:
    """Refuse data that the download loaded another way than ``store`` says: a
    mistake in Sync, which would add or remove people."""
    if not all(map(member_is_active, data.members.values())) or not all(
        map(family_is_active, data.families.values())
    ):
        raise ValueError("The ParishSoft data has inactive people or families.")
    # The loader notes on each member the ministries whose terms count on its
    # day, before it drops any row.
    linked = {
        (number, name)
        for number, member in data.members.items()
        for name in member["py ministries"]
    }
    current = {
        (row.get("py member duid"), roster["name"])
        for roster in data.ministry_type_memberships.values()
        for row in roster["membership"]
        if row.get("py member duid") in data.members
        and ministry_membership_is_current(row, today=today)
    }
    if linked != current:
        raise ValueError(
            "The ParishSoft data was loaded for another day, or without "
            "rows_follow_member."
        )


def add_roster(
    out: Writer,
    data: ParishSoftData,
    kind: str,
    entity_id: int,
    roster: Mapping[str, Any],
    today: dt.date,
    counts: Counts,
    seen: Strangers,
) -> None:
    """Write one roster and its rows, and count them. Whether it can be used is
    judged by the rows that count today: what ended long ago says nothing of
    those who would be removed now."""
    who, people = "member", data.members
    if kind == FAMILY_WORKGROUP:
        who, people = "family", data.families
    own = Strangers(who)
    for row in roster["membership"]:
        person = row.get(f"py {who} duid")
        if person is None:
            # Skipped, it would look as if somebody had left.
            raise StepFailed(
                f"ParishSoft's list of who is in {numbered(Use(kind, entity_id))} "
                f"has a row that names no {who}."
            )
        counted = kind != MINISTRY or ministry_membership_is_current(row, today=today)
        for each in (seen, own) if counted else (seen,):
            each.rows += 1
            if person not in people:
                each.unknown += 1
                each.people.add((who, person))
        if person not in people:
            continue
        if who == "member":
            family = row.get("py family duid")
            counts.former += family not in (None, int(people[person]["familyDUID"]))
        if kind == MINISTRY:
            counts.undated += not (row.get("startDate") or row.get("endDate"))
        if not counted:
            continue
        role = (row.get("ministryRoleName") or "") if kind == MINISTRY else ""
        out.add("rows", {"kind": kind, "id": entity_id, "person": person, "role": role})
    name, unusable = roster["name"] or "", ""
    if own.nobody_known():
        unusable, what = "all", Unusable.what
    elif own.mostly_unknown():
        unusable, what = "most", MostlyUnusable.what
    if unusable:
        counts.unusable += 1
        title = numbered(Use(kind, entity_id))
        LOGGER.warning(
            "%s (%r) %s (%d of %d rows). What it fills is left alone.",
            title,
            name,
            what,
            own.unknown,
            own.rows,
        )
    counts.rosters += 1
    record = {"kind": kind, "id": entity_id, "name": name, "unusable": unusable}
    out.add("rosters", record)


def complete(
    records: Iterable[Mapping[str, Any]], names: Iterable[str], what: str
) -> None:
    """End the step if there is no record, or if none of them has one of
    ``names``: ParishSoft then calls it something else, and everyone would look
    as if they had no address."""
    given = set().union(*records)
    if not given:
        raise StepFailed(f"ParishSoft lists no active {what}.")
    if lacking := sorted(set(names) - given):
        raise StepFailed(
            f"ParishSoft's {what} came without {', '.join(lacking)}, which Sync needs."
        )


def kept(record: Mapping[str, Any], names: Iterable[str]) -> dict[str, Any]:
    """A plain copy with only ``names``. What ParishSoft left out stays out."""
    return {name: record[name] for name in sorted(names) if name in record}


# ---- Reading -----------------------------------------------------------------


def load(ctx: Context) -> Parish:
    """The data that this run's download made. All of it is read, and so known
    to be whole, before anything is returned. The step fails if another organization
    was confirmed since: nobody's groups are filled with another parish's people."""

    def read(collection: str) -> Iterable[dict[str, Any]]:
        return ctx.datasets.read(DATASET, collection)

    if [each["number"] for each in read("organization")] != [organization()]:
        raise StepFailed(
            "The ParishSoft organization was changed after the data was loaded, so "
            "the data wasn't used. The next run loads the right one."
        )
    families = {each["id"]: Family(each["record"]) for each in read("families")}
    members = {}
    for each in read("members"):
        member = Member(each["record"])
        member["py emailAddresses"] = []
        normalize_member_email(member)
        if each["contact"]:
            member["py contactInfo"] = Contact(each["contact"])
        members[each["id"]] = member
    normalize_dates(list(members.values()), ["birthdate"])
    link_families_and_members(families, members)
    make_member_friendly_names(members)

    asked = {each["kind"]: each["ids"] for each in read("asked")}
    people = {MINISTRY: members, MEMBER_WORKGROUP: members, FAMILY_WORKGROUP: families}
    rows: dict[tuple[str, int], list[Row]] = {}
    for each in read("rows"):
        row = Row(people[each["kind"]][each["person"]], each["role"])
        rows.setdefault((each["kind"], each["id"]), []).append(row)
    found: dict[str, dict[int, Roster]] = {kind: {} for kind in people}
    unusable: dict[str, dict[int, str]] = {kind: {} for kind in people}
    for each in read("rosters"):
        kind, entity_id = each["kind"], each["id"]
        given = tuple(rows.get((kind, entity_id), ()))
        found[kind][entity_id] = Roster(entity_id, each["name"], given)
        if each["unusable"]:
            unusable[kind][entity_id] = each["unusable"]
    looked_at = {each["module"]: each["number"] for each in read("settings")}
    # A module that the download didn't know of would be left alone in every run.
    newer = (ctx.config_revision or 0) > (looked_at.get(ctx.module) or 0) > 0
    return Parish(
        families,
        members,
        *(
            Rosters(kind, asked[kind], found[kind], unusable[kind], newer)
            for kind in (MINISTRY, MEMBER_WORKGROUP, FAMILY_WORKGROUP)
        ),
    )
