"""A made-up ParishSoft, a download of it, and a module that reads the result
(#2219). ``ANSWERS`` is what ParishSoft says for each list, and ``TODAY`` the
day that the download asks for. It asks for the rosters of ``CHOICE``, or if that
is None for those that the settings name. ``FILLED`` is who the reader put in
each choir, and ``WRITTEN`` the rules for which it did. Two rules may fill one
choir. All names and addresses are made up.
"""

import copy
import dataclasses
import datetime as dt
from types import SimpleNamespace

from pydantic import Field

from parishkit.parishsoft import RosterChoice, load_families_and_members
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs.context import Context, MissingReference
from parishkit.sync.jobs.wanted import Wanted
from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.references import (
    PSMemberWorkgroupRef,
    PSMinistryRef,
    Use,
)
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.parishsoft import data

from .sharing import NoSettings

HERE = "sync.fake_module.parish"
PATHS = [f"{HERE}.DOWNLOAD", f"{HERE}.CHOIRS"]
REALLY = [f"{HERE}.REAL", f"{HERE}.CHOIRS"]
WRONG = [f"{HERE}.DOWNLOAD", f"{HERE}.HASTY"]
QUIETLY = [f"{HERE}.DOWNLOAD", f"{HERE}.QUIET"]
CREDULOUSLY = [f"{HERE}.DOWNLOAD", f"{HERE}.CREDULOUS"]
ANSWERS: dict[str, list[dict]] = {}
CHOICE = RosterChoice()
TODAY = dt.date(2031, 5, 4)
OURS = 5  # the parish's organization
FILLED: dict[str, list[str]] = {}
WRITTEN: set[str] = set()


def member(number: int, family: int, first: str, **more) -> dict:
    """A member as ParishSoft sends one, with more than Sync keeps."""
    return {
        "memberDUID": number,
        "familyDUID": family,
        "firstName": first,
        "lastName": "Example",
        "memberStatus": "Active",
        "memberType": "Head",
        "emailAddress": f"{first}@Example.org",
        "mobilePhone": "502-555-0100",
        "homePhone": None,
        "birthdate": "1980-02-29T00:00:00",
        "family_PublishEMail": True,
        "family_PublishPhone": True,
        "allergies": "Peanuts",
    } | more


def family(number: int, **more) -> dict:
    """A family as ParishSoft sends one, with more than Sync keeps."""
    return {
        "familyDUID": number,
        "registeredOrganizationID": 5,
        "famGroupID": 10,
        "primaryAddress1": "1 Example St",
        "primaryAddress2": None,
        "primaryCity": "Louisville",
        "primaryState": "KY",
        "primaryPostalCode": "40223",
        "eMailAddress": "home@example.org",
        "envelopeNumber": 77,
    } | more


def term(who: int, role: str, start: str | None, end: str | None = None) -> dict:
    """A row of a ministry's roster."""
    return {
        "memberId": who,
        "familyId": 2 if who == 14 else 1,  # Dan's
        "ministryRoleName": role,
        "startDate": start,
        "endDate": end,
    }


def answers() -> dict[str, list[dict]]:
    """Two families and four members, one of them inactive; two ministries of
    one name, and one without anybody."""
    return {
        "families/search": [family(1), family(2)],
        "families/group/lookup/list": [{"famGroupID": 10, "famGroup": "Active"}],
        "members/search": [
            member(11, 1, "Ann", emailAddress="Ann@Example.org; a2@example.org"),
            member(12, 1, "Bob", family_PublishEMail=False, emailAddress=None),
            member(13, 1, "Cleo", memberStatus="Inactive"),
            member(14, 2, "Dan", family_PublishPhone=False, birthdate=None),
        ],
        "members/contact/list": [
            {"memberDUID": 11, "nickName": "Annie", "maidenName": "Sample"}
        ],
        "families/workgroup/list": [
            {"workgroupDUID": 100, "workgroupID": 100, "workgroupName": "Ushers"}
        ],
        "families/workgroup/100/list": [{"familyId": 2}],
        "members/workgroup/lookup/list": [
            {"id": 200, "name": "Council"},
            {"id": 201, "name": "Council Ldr"},
        ],
        "members/workgroup/200/list": [
            {"memberId": 11, "familyId": 1},
            {"memberId": 13, "familyId": 1},
        ],
        "members/workgroup/201/list": [{"memberId": 14, "familyId": 2}],
        "ministry/type/list": [
            {"id": 300, "name": "Readers"},
            {"id": 301, "name": "Readers"},
            {"id": 302, "name": "Nobody"},
        ],
        "ministry/300/minister/list": [
            term(11, "Chairperson", "2000-01-01"),
            term(11, "Minister", "2000-01-01"),
            term(12, "", "2000-01-01"),
        ],
        "ministry/301/minister/list": [term(14, "Minister", "2000-01-01")],
        "ministry/302/minister/list": [],
    }


def confirm() -> None:
    """Have the parish's organization confirmed in Settings."""
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"parishsoft_organization_id": OURS}
    )


class Client:
    """What the download uses of its client, with ``ANSWERS``."""

    config = SimpleNamespace(organization_id=OURS)

    def validate_organization(self) -> int:
        """The organization's number."""
        return OURS

    def get(self, endpoint: str, *args, **options) -> list[dict]:
        """One list, however it is asked for."""
        return copy.deepcopy(ANSWERS[endpoint])

    get_paginated = post_paginated = get


def loaded(**changes):
    """What the shared loader makes of it, for the choice and the day."""
    options = {
        "active_only": True,
        "parishioners_only": False,
        "rosters": CHOICE,
        "today": TODAY,
        "rows_follow_member": True,
    }
    return load_families_and_members(Client(), **options | changes)


def chosen(wanted: Wanted) -> Wanted:
    """What the download goes by if it is to load ``CHOICE``. Where that lacks a
    roster that the settings name, those were saved while it ran: it has seen
    only the ones before."""
    uses = {
        Use(kind, each)
        for kind, ids in (
            (data.MINISTRY, CHOICE.ministries),
            (data.MEMBER_WORKGROUP, CHOICE.member_workgroups),
            (data.FAMILY_WORKGROUP, CHOICE.family_workgroups),
        )
        for each in ids
    }
    settings = wanted.settings
    if wanted.uses - uses:
        settings = {module: number - 1 for module, number in settings.items()}
    return Wanted(frozenset(uses), settings)


def download(ctx: Context) -> str:
    """Make the data."""
    if CHOICE is not None:
        ctx.wanted = chosen(ctx.wanted)
    return str(data.make(ctx, Client(), source=data.source(), today=TODAY))


class ChoirRule(Record):
    """Who is in a choir. Another rule may add to the same one."""

    choir: str = Field(title="Choir", min_length=1)
    ministries: list[PSMinistryRef] = Field(default_factory=list, title="Ministries")
    workgroups: list[PSMemberWorkgroupRef] = Field(
        default_factory=list, title="Workgroups"
    )


class ChoirsConfig(ConfigModel):
    """The rules."""

    rules: list[ChoirRule] = Field(default_factory=list, title="Rules")


def names_in(parish: data.Parish, rule: ChoirRule) -> list[str]:
    """Everyone that a rule brings."""
    rosters = [parish.ministries[each] for each in rule.ministries]
    rosters += [parish.member_workgroups[each] for each in rule.workgroups]
    return [row.person["py friendly name FL"] for each in rosters for row in each.rows]


def fill(choir: str, rules: list[ChoirRule], names: list[str]) -> None:
    """Make a choir hold these and nobody else."""
    FILLED[choir] = names
    WRITTEN.update(rule.id for rule in rules)


def sing(ctx: Context) -> str:
    """As the docstring of ``data`` shows: each choir by itself, and only once
    all of its rules could be used."""
    parish, changed = data.load(ctx), 0
    choirs: dict[str, list[ChoirRule]] = {}
    for rule in ctx.config.rules:
        choirs.setdefault(rule.choir, []).append(rule)
    for choir, rules in choirs.items():
        try:
            names = [name for rule in rules for name in names_in(parish, rule)]
        except MissingReference:
            continue
        except data.NotLoaded:
            changed += 1
            continue
        fill(choir, rules, names)
    return " ".join(["Done.", *data.left_alone(changed)])


def sing_quietly(ctx: Context) -> str:
    """Wrong: it doesn't say which rules it left alone."""
    sing(ctx)
    return "Done."


def sing_hastily(ctx: Context) -> str:
    """Wrong: a choir is filled from the rules that could be used, and so loses
    everyone whom only the other brings."""
    parish, changed = data.load(ctx), 0
    choirs: dict[str, list[ChoirRule]] = {}
    names: dict[str, list[str]] = {}
    for rule in ctx.config.rules:
        try:
            found = names_in(parish, rule)
        except MissingReference:
            continue
        except data.NotLoaded:
            changed += 1
            continue
        choirs.setdefault(rule.choir, []).append(rule)
        names.setdefault(rule.choir, []).extend(found)
    for choir, rules in choirs.items():
        fill(choir, rules, names[choir])
    return " ".join(["Done.", *data.left_alone(changed)])


def sing_credulously(ctx: Context) -> str:
    """Wrong: a roster that can't be used counts as one without anybody."""
    usual = data.Rosters.__getitem__

    def taken_for_empty(self, entity_id):
        """A module that looks past the error."""
        if entity_id in self._unusable:
            return data.Roster(entity_id, "", ())
        return usual(self, entity_id)

    data.Rosters.__getitem__ = taken_for_empty
    try:
        return sing(ctx)
    finally:
        data.Rosters.__getitem__ = usual


DOWNLOAD = Manifest(
    name="made-up-parishsoft",
    title="ParishSoft (made up)",
    version="0.1.0",
    description="Makes the ParishSoft data from made-up answers.",
    config_model=NoSettings,
    jobs=(Job("sync", "Download", None, 600, 120, f"{HERE}.download"),),
    produces=(data.DATASET,),
)
REAL = dataclasses.replace(
    DOWNLOAD,
    jobs=(
        Job(
            "sync", "Download", None, 900, 240, "parishkit.sync.parishsoft.download.run"
        ),
    ),
    core_credentials=("parishsoft",),
)
CHOIRS = Manifest(
    name="choirs",
    title="Choirs",
    version="0.1.0",
    description="Reads the ParishSoft data (made up).",
    config_model=ChoirsConfig,
    jobs=(Job("sync", "Choirs", "every 1h", 600, 120, f"{HERE}.sing"),),
    consumes=(data.DATASET,),
)
HASTY = dataclasses.replace(
    CHOIRS,
    jobs=(Job("sync", "Choirs", "every 1h", 600, 120, f"{HERE}.sing_hastily"),),
)
CREDULOUS = dataclasses.replace(
    CHOIRS,
    jobs=(Job("sync", "Choirs", "every 1h", 600, 120, f"{HERE}.sing_credulously"),),
)
QUIET = dataclasses.replace(
    CHOIRS,
    jobs=(Job("sync", "Choirs", "every 1h", 600, 120, f"{HERE}.sing_quietly"),),
)
