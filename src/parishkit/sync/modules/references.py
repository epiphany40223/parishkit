"""Durable references to upstream entities (modules spec, References).

Config refers to a ministry, a Google Group or a file by its durable ID,
never by name. A module declares such a field with one of the types here,
or a list of them, anywhere in its config model (a union's variants
included)::

    group: GoogleGroupRef = Field(title="Google Group")
    ministries: list[PSMinistryRef] = Field(default_factory=list)

``schema.read`` reads either as a "reference" field. The document holds the
ID alone: a number for ParishSoft, text for the others. No service is asked
when a record is saved, so one whose reference has gone missing upstream can
still be edited. A newly chosen ID comes with the proof that Sync showed it
(``pickers``).

``names`` and ``broken`` read the current-names table (``names.py``). An
entity that no service has shown yet goes by its kind and ID ("Ministry
4417").

A form reads a reference, or a list of them, of a kind that Sync can list
(``forms.has_picker``). One of another kind has no picker yet: a save keeps
what is stored, and Change says ``PICKERS``.
"""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, NamedTuple

from pydantic import AfterValidator, Field


@dataclass(frozen=True)
class Kind:
    """A kind of upstream entity: what one is called, where it lives, the
    type of its ID, the kind of credential that reads it, and whether IDs
    that differ only by case name the same one (``any_case``; an email
    address always does). ``core_slot`` names Sync's own credential slot
    for it, if it has one: any other kind is read with a slot of the module
    (``Manifest.lookups``)."""

    title: str
    where: str
    id_type: type
    credential: str
    core_slot: str = ""
    any_case: bool = False

    def key(self, value):
        """What an ID is compared by, to tell whether two name the same
        entity: two Drive files' IDs may differ only by case, while a
        calendar's or an address's case says nothing (the CLI tools ignore
        it too)."""
        if isinstance(value, str) and (self.any_case or "@" in value):
            return value.casefold()
        return value

    @property
    def called(self) -> str:
        """What one is called in the middle of a sentence: "calendar",
        "Google Group"."""
        return self.title if self.title.startswith("Google") else self.title.lower()

    @property
    def several(self) -> str:
        """The same for several: "ministries", "Google Groups"."""
        ends_in_y = self.called.endswith("y")
        return f"{self.called[:-1]}ies" if ends_in_y else f"{self.called}s"


PARISHSOFT = ("ParishSoft", int, "api_key", "parishsoft")
GOOGLE = "google_service_account"
KINDS = {
    "ps_ministry": Kind("Ministry", *PARISHSOFT),
    "ps_member_workgroup": Kind("Member workgroup", *PARISHSOFT),
    "ps_family_workgroup": Kind("Family workgroup", *PARISHSOFT),
    "cc_list": Kind("List", "Constant Contact", str, "oauth"),
    "google_group": Kind("Google Group", "Google", str, GOOGLE),
    "calendar": Kind("Calendar", "Google Calendar", str, GOOGLE, any_case=True),
    "drive_file": Kind("File", "Google Drive", str, GOOGLE),
}


@dataclass(frozen=True)
class Reference:
    """Marks a field's type as the ID of one entity of ``kind`` (a key of
    ``KINDS``). A field that holds several is a list of the marked type."""

    kind: str

    def __post_init__(self):
        """Refuse a kind no picker could ever offer."""
        if self.kind not in KINDS:
            raise ValueError(f"A reference's kind must be one of {sorted(KINDS)}.")


def unspaced(value: str) -> str:
    """Refuse an ID that is blank or has spaces around it: no service gives
    one, and it would name nothing."""
    if value != value.strip():
        raise ValueError("An ID can't be blank or have spaces around it.")
    return value


# Strict: the ID is stored in its own type or refused, never converted.
NumberId = Annotated[int, Field(strict=True, gt=0)]
TextId = Annotated[str, Field(strict=True, min_length=1), AfterValidator(unspaced)]

PSMinistryRef = Annotated[NumberId, Reference("ps_ministry")]
PSMemberWorkgroupRef = Annotated[NumberId, Reference("ps_member_workgroup")]
PSFamilyWorkgroupRef = Annotated[NumberId, Reference("ps_family_workgroup")]
CCListRef = Annotated[TextId, Reference("cc_list")]
GoogleGroupRef = Annotated[TextId, Reference("google_group")]
CalendarRef = Annotated[TextId, Reference("calendar")]
DriveFileRef = Annotated[TextId, Reference("drive_file")]


class Use(NamedTuple):
    """One reference held in config: its kind and the ID."""

    kind: str
    id: int | str


PICKERS = (
    "Choosing these arrives in a later version of Sync. Saving keeps what is set here."
)


def names(uses: Iterable[Use]) -> Mapping[Use, str]:
    """The current names of ``uses``, leaving out any not known. Asked once
    for all that a page or a change shows (``naming``), some of them while
    a save holds the database, so it reads what is stored and never asks
    the service."""
    from . import names as table  # needs the models, which need Django

    return table.current(uses)


# The names known to what is being drawn (``naming``).
_KNOWN: ContextVar[Mapping[Use, str] | None] = ContextVar("names", default=None)


@contextmanager
def naming(uses: Iterable[Use]):
    """Ask for the names of ``uses`` in one question, for ``name`` inside
    the block. A block inside another asks only for what that one didn't."""
    known = _KNOWN.get() or {}
    new = set(uses) - known.keys()
    if new:
        found = names(new)
        known = {**known, **{use: found.get(use) or numbered(use) for use in new}}
    token = _KNOWN.set(known)
    try:
        yield
    finally:
        _KNOWN.reset(token)


def name(use: Use) -> str:
    """How a reference is shown: its current name, or its kind and ID. What
    shows several asks for them all first (``naming``); one that wasn't
    asked for is asked for alone."""
    known = (_KNOWN.get() or {}).get(use)
    return known or names({use}).get(use) or numbered(use)


def numbered(use: Use) -> str:
    """A reference whose name isn't known: "Ministry 4417"."""
    return f"{KINDS[use.kind].title} {use.id}"


class Checked(NamedTuple):
    """What is known of some uses: those ``missing`` upstream, those
    ``unchecked``, for which no service has answered yet, and when the
    oldest of the answers that this rests on was asked for (``as_of``;
    ``None`` without an answer). Those ``unsure`` were asked about, the
    longest ago at ``tried``, but no service ever gave a clear answer."""

    missing: frozenset[Use] = frozenset()
    unchecked: frozenset[Use] = frozenset()
    as_of: datetime | None = None
    unsure: frozenset[Use] = frozenset()
    tried: datetime | None = None


def broken(uses: Iterable[Use], kinds: Iterable[str] = ()) -> Checked | None:
    """Which of ``uses`` Sync can no longer find upstream and which it
    hasn't checked, or ``None`` while nobody knows anything: no service has
    answered yet for any entity of these kinds. The pages then offer no
    Broken filter, rather than say that nothing is broken. Asked once for a
    whole table, with the ``kinds`` its records can hold, so that deleting
    the last record that uses one doesn't look like not knowing."""
    from . import names as table

    uses = set(uses)
    return table.checked(uses, {use.kind for use in uses} | set(kinds))
