"""The module's manifest and its settings."""

from typing import Annotated

from pydantic import AfterValidator, Field

from parishkit.sync.modules import domains as names
from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.references import CalendarRef
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot

from . import trial


class Calendar(Record):
    """One room, or anything else that is booked by inviting its calendar. It
    goes by the calendar's name at Google."""

    model_config = {"title": "Calendar"}

    calendar: CalendarRef = Field(
        title="Calendar",
        description="A room or other calendar that people book by inviting it "
        "to their event.",
        json_schema_extra={"unique": True},
    )
    conflicts: bool = Field(
        True,
        title="Check for conflicts",
        description="Decline a booking when the calendar already has something "
        "then. If Off, bookings may overlap.",
    )


class Config(ConfigModel):
    """The module's settings. They may be saved without a domain, but a run
    without one answers nothing."""

    domains: Annotated[
        list[Annotated[str, AfterValidator(names.domain)]], AfterValidator(names.once)
    ] = Field(
        default_factory=list,
        title="Who may book",
        description="The part after the @ in the addresses of people who may "
        "book, such as example.org. Enter a subdomain, such as "
        "staff.example.org, by itself. Anyone else is declined. Without a domain, "
        "Sync answers nothing.",
    )
    most_declines: int = Field(
        25,
        ge=1,
        le=1000,
        title="Most reservations to decline in one run",
        description="If more would be declined, Sync answers none and tells "
        "you. A series counts as one.",
    )
    calendars: list[Calendar] = Field(default_factory=list, title="Calendars")


MANIFEST = Manifest(
    name="calendar-reservations",
    title="Calendar reservations",
    version="1.0.0",
    description="Accepts or declines the invitations that wait on the parish's "
    "room calendars." + (f" {trial.WORDS}" if trial.TRIAL else ""),
    config_model=Config,
    jobs=(
        Job(
            "answer",
            "Calendar reservations",
            "every 15m",
            15 * 60,
            4 * 60,
            "parishkit.sync.calendar_reservations.job.run",
        ),
    ),
    credentials={"google": Slot(("google_service_account",), "Google Workspace")},
    lookups={"calendar": "google"},
)
