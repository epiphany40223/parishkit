"""The module's manifest and its settings.

It isn't in ``SYNC_MODULES`` yet: the job named here comes with a later slice
(docs/specs/sync/calendar-reservations/tasks.md).
"""

import re
from typing import Annotated

from pydantic import AfterValidator, Field, field_validator

from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.references import CalendarRef
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot

from .domains import plain

# Two or more labels of letters, digits and dashes, in the form in which domains
# are compared. The last isn't a number, as in an IP address.
LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN = re.compile(rf"({LABEL}\.)+(?![0-9]+$){LABEL}")


def domain(value: str) -> str:
    """One domain, in lower case. It is stored with the letters it was typed
    with, so that the person knows it again."""
    value = value.strip().lower()
    if "@" in value:
        raise ValueError("Enter only the part after the @, such as example.org.")
    form = plain(value)
    if len(form) > 253 or not DOMAIN.fullmatch(form):
        raise ValueError("Enter a domain, such as example.org.")
    return value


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

    domains: list[Annotated[str, AfterValidator(domain)]] = Field(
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

    @field_validator("domains")
    @classmethod
    def once(cls, domains: list[str]) -> list[str]:
        """Each domain is listed once, however it is written."""
        if len(domains) != len(set(map(plain, domains))):
            raise ValueError("The same domain is listed twice.")
        return domains


MANIFEST = Manifest(
    name="calendar-reservations",
    title="Calendar reservations",
    version="1.0.0",
    description="Accepts or declines the invitations that wait on the parish's "
    "room calendars.",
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
