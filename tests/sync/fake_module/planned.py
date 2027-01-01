"""Made-up modules shaped like the real ones that are planned (#2216, phase 4).

Each declares what its spec asks for (parishsoft-download, google-groups,
ministry-rosters, calendar-reservations and constant-contact), so a hook a
real module could not use shows here first: references alone, in lists,
unions, lists of unions and groups, unique or not; datasets with their
producer; credential slots, Sync's own included; and one job or two. The
data is fake, and so are the jobs: no function has their names.
Tests list them with ``settings.SYNC_MODULES = PATHS``.
"""

from typing import Annotated, Literal

from pydantic import Field

from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.references import (
    CalendarRef,
    CCListRef,
    DriveFileRef,
    GoogleGroupRef,
    PSMemberWorkgroupRef,
    PSMinistryRef,
)
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot

PATHS = [
    f"sync.fake_module.planned.{name}"
    for name in ("DOWNLOAD", "GROUPS", "ROSTERS", "CALENDARS", "CONTACTS")
]
GOOGLE = {"google": Slot(("google_service_account",), "Google Workspace")}
UNIQUE = {"unique": True}


class DownloadConfig(ConfigModel):
    """The ParishSoft download has nothing to set here."""


class MinistrySource(ConfigModel):
    """The members of ministries."""

    model_config = {"title": "Ministries"}

    type: Literal["ministries"] = "ministries"
    ministries: list[PSMinistryRef] = Field(default_factory=list, title="Ministries")


class WorkgroupSource(ConfigModel):
    """A workgroup's members, and its leaders' workgroups."""

    model_config = {"title": "Workgroup"}

    type: Literal["workgroup"] = "workgroup"
    base: PSMemberWorkgroupRef | None = Field(None, title="Workgroup")
    leaders: list[PSMemberWorkgroupRef] = Field(
        default_factory=list, title="Leader workgroups"
    )


Source = Annotated[MinistrySource | WorkgroupSource, Field(discriminator="type")]


class GroupRule(Record):
    """One group and where its members come from. It has no label of its
    own, as its config holds only IDs."""

    model_config = {"title": "Rule"}

    group: GoogleGroupRef = Field(
        title="Google Group",
        description="The group this rule keeps in step.",
        json_schema_extra=UNIQUE,
    )
    enabled: bool = Field(False, title="On")
    notify: str = Field("", title="Notify")
    sources: list[Source] = Field(
        default_factory=list,
        title="Sources",
        json_schema_extra={"item_title": "Source"},
    )


class GroupsConfig(ConfigModel):
    """The Google Groups module's settings."""

    leader_roles: list[str] = Field(default_factory=list, title="Leader roles")
    rules: list[GroupRule] = Field(default_factory=list, title="Rules")


class RoleSheet(ConfigModel):
    """Some roles of a roster, in a spreadsheet of their own."""

    name: str = Field("", title="Name")
    spreadsheet: DriveFileRef | None = Field(None, title="Spreadsheet")


class MinistryTarget(ConfigModel):
    """A roster of ministries."""

    model_config = {"title": "Ministry roster"}

    type: Literal["ministry"] = "ministry"
    ministries: list[PSMinistryRef] = Field(default_factory=list, title="Ministries")
    role_sheets: list[RoleSheet] = Field(default_factory=list, title="Role sheets")


class WorkgroupTarget(ConfigModel):
    """A roster of a workgroup."""

    model_config = {"title": "Workgroup roster"}

    type: Literal["workgroup"] = "workgroup"
    base: PSMemberWorkgroupRef | None = Field(None, title="Workgroup")
    leader: PSMemberWorkgroupRef | None = Field(None, title="Leader workgroup")


class Roster(Record):
    """One roster. What it lists is a union inside the record, as a
    collection holds one kind of record."""

    model_config = {"title": "Roster"}

    spreadsheet: DriveFileRef = Field(title="Spreadsheet", json_schema_extra=UNIQUE)
    target: Annotated[MinistryTarget | WorkgroupTarget, Field(discriminator="type")] = (
        Field(default_factory=MinistryTarget, title="Lists")
    )


class RostersConfig(ConfigModel):
    """The rosters module's settings."""

    rosters: list[Roster] = Field(default_factory=list, title="Rosters")


class Calendar(Record):
    """One calendar to audit."""

    model_config = {"title": "Calendar"}

    calendar: CalendarRef = Field(title="Calendar", json_schema_extra=UNIQUE)
    conflicts: bool = Field(True, title="Check for conflicts")


class CalendarsConfig(ConfigModel):
    """The calendar module's settings."""

    domains: list[str] = Field(default_factory=list, title="Acceptable domains")
    calendars: list[Calendar] = Field(default_factory=list, title="Calendars")


class TwoTablesConfig(CalendarsConfig):
    """Two tables of calendars, which no planned module has."""

    halls: list[Calendar] = Field(default_factory=list, title="Halls")


class RoomSource(ConfigModel):
    """One room's calendar."""

    model_config = {"title": "Room"}

    type: Literal["room"] = "room"
    room: CalendarRef | None = Field(None, title="Room")


class OtherSource(ConfigModel):
    """Words alone."""

    model_config = {"title": "Other"}

    type: Literal["other"] = "other"
    words: str = Field("", title="Words")


Place = Annotated[RoomSource | OtherSource, Field(discriminator="type")]


class Building(Record):
    """A calendar wherever a field can hold one: alone, left empty, in a
    union and in a list of unions."""

    model_config = {"title": "Building"}

    main: CalendarRef = Field(title="Main calendar")
    spare: CalendarRef | None = Field(None, title="Spare calendar")
    note: str = Field("", title="Note")
    place: Place = Field(default_factory=RoomSource, title="Place")
    places: list[Place] = Field(
        default_factory=list, title="Places", json_schema_extra={"item_title": "Place"}
    )


class BuildingsConfig(ConfigModel):
    """The settings of a module that no one plans."""

    home: CalendarRef | None = Field(None, title="Home calendar")
    buildings: list[Building] = Field(default_factory=list, title="Buildings")


class Team(Record):
    """Lists of references: of numbers and of texts, on the record itself, in
    a union and in a list of unions."""

    model_config = {"title": "Team"}

    name: str = Field("", title="Name")
    ministries: list[PSMinistryRef] = Field(
        default_factory=list,
        title="Ministries",
        description="Members of any of these ministries are on the team.",
    )
    rooms: list[CalendarRef] = Field(default_factory=list, title="Room calendars")
    source: Source = Field(default_factory=WorkgroupSource, title="Leaders")
    sources: list[Source] = Field(
        default_factory=list,
        title="Sources",
        json_schema_extra={"item_title": "Source"},
    )

    @property
    def label(self) -> str:
        """A team goes by its name."""
        return self.name


class TeamsConfig(ConfigModel):
    """The settings of another module that no one plans."""

    teams: list[Team] = Field(default_factory=list, title="Teams")


class Mapping(Record):
    """One workgroup and the list it fills. Two mappings of one list would
    remove each other's members, but one workgroup may fill several."""

    model_config = {"title": "Mapping"}

    workgroup: PSMemberWorkgroupRef = Field(title="Workgroup")
    target: CCListRef = Field(title="List", json_schema_extra=UNIQUE)
    notify: str = Field("", title="Notify")


class ContactsConfig(ConfigModel):
    """The Constant Contact module's settings."""

    update_names: bool = Field(False, title="Update names")
    mappings: list[Mapping] = Field(default_factory=list, title="Mappings")


def planned(name, title, model, *more_jobs, **declared) -> Manifest:
    """A module with an hourly job, and any ``more_jobs`` after it. The job
    of one that makes a dataset has no schedule."""
    schedule = None if "produces" in declared else "every 1h"
    return Manifest(
        name=name,
        title=title,
        version="0.1.0",
        description=f"{title} (made up).",
        config_model=model,
        jobs=(
            # A name that says what the job does needs no "sync".
            Job(
                "sync",
                title if title.endswith("download") else f"{title} sync",
                schedule,
                600,
                120,
                "fake.jobs.sync",
            ),
            *more_jobs,
        ),
        **declared,
    )


DOWNLOAD = planned(
    "parishsoft",
    "ParishSoft download",
    DownloadConfig,
    produces=("parishsoft.core",),
    core_credentials=("parishsoft",),
)
GROUPS = planned(
    "google-groups",
    "Google Groups",
    GroupsConfig,
    consumes=("parishsoft.core",),
    credentials=GOOGLE,
    lookups={"google_group": "google"},
)
ROSTERS = planned(
    "rosters",
    "Ministry rosters",
    RostersConfig,
    consumes=("parishsoft.core",),
    credentials=GOOGLE,
    lookups={"drive_file": "google"},
)
CALENDARS = planned(
    "calendars",
    "Calendars",
    CalendarsConfig,
    credentials=GOOGLE,
    lookups={"calendar": "google"},
)
TWO_TABLES = planned(  # in no list: a test installs it in place of CALENDARS
    "calendars",
    "Calendars",
    TwoTablesConfig,
    credentials=GOOGLE,
    lookups={"calendar": "google"},
)
BUILDINGS = planned(  # in no list: for the tests of the pickers
    "buildings",
    "Buildings",
    BuildingsConfig,
    credentials=GOOGLE,
    lookups={"calendar": "google"},
)
TEAMS = planned(  # in no list: for the tests of the picker for several
    "teams",
    "Teams",
    TeamsConfig,
    credentials=GOOGLE,
    core_credentials=("parishsoft",),
    lookups={"calendar": "google"},
)
CONTACTS = planned(
    "constant-contact",
    "Constant Contact",
    ContactsConfig,
    Job(
        "unsubscribed-report",
        "Unsubscribed report",
        "weekly mon 06:00",
        300,
        60,
        "fake.jobs.report",
    ),
    consumes=("parishsoft.core",),
    credentials={"constant_contact": Slot(("oauth",), "Constant Contact")},
    lookups={"cc_list": "constant_contact"},
)
