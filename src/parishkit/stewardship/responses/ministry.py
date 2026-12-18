"""Pure Ministry visibility, roster projection and complete-answer validation."""

from dataclasses import dataclass

from parishkit.stewardship.campaigns.active_roles import role_counts
from parishkit.stewardship.source.catalog_names import ministry_display_name


class InvalidMinistrySource(ValueError):
    """Unrepresentable scoped catalog/roster data, never its private payload."""


class InvalidMinistryAnswers(ValueError):
    """Static errors use only trusted entity paths, not forged input identifiers."""

    def __init__(self, fields):
        self.fields = dict(fields)
        super().__init__("Please review the Ministry choices.")


def _unavailable():
    """Keep source values and malformed identifiers out of error diagnostics."""
    raise InvalidMinistrySource("The Ministry form inputs are unavailable.") from None


def _duid(value):
    """Use the source system's exact positive integer identity domain."""
    return type(value) is int and 0 < value < 2**31


def _source_key(value):
    """Reject alternate spellings instead of aliasing another source key."""
    if type(value) is not str or not value.isascii() or not value.isdecimal():
        _unavailable()
    if len(value) > 10 or not _duid(int(value)) or str(int(value)) != value:
        _unavailable()
    return int(value)


@dataclass(frozen=True)
class MinistryOption:
    """One visible catalog identity and its current bounded display label."""

    duid: int
    name: str


@dataclass(frozen=True)
class MinistryInputs:
    """Only visible options and this Family's current active-Member memberships."""

    options: tuple[MinistryOption, ...]
    memberships: tuple[tuple[int, tuple[int, ...]], ...]

    def comparison(self):
        """Option labels, identities and scoped roster all affect reviewed inputs."""
        return (
            tuple((option.duid, option.name) for option in self.options),
            self.memberships,
        )


def ministry_inputs(catalog, roster, *, member_duids, selected_duids, inactive_roles):
    """Intersect the current catalog with the campaign's Ministry selection.

    The caller supplies a single retained snapshot. Every selected Ministry
    in the catalog is offered: there is no local active/inactive override
    (#1267), and upstream's incidental active flag is ignored. Hidden labels
    and memberships never enter the returned projection.
    Multiple current roster roles reduce to one Member/Ministry membership,
    for which one role that counts is enough: ``inactive_roles`` are the
    campaign's that don't (``active_roles.inactive_keys``, #3369).
    Option labels are display-safe names from ``ministry_display_name``.
    """
    if (
        type(catalog) not in {list, tuple}
        or type(roster) not in {list, tuple}
        or type(member_duids) not in {list, tuple}
        or type(selected_duids) not in {list, tuple}
        or any(not _duid(value) for value in member_duids)
        or len(member_duids) != len(set(member_duids))
        or any(not _duid(value) for value in selected_duids)
        or len(selected_duids) != len(set(selected_duids))
    ):
        _unavailable()
    indexed = {}
    for row in catalog:
        if (
            type(row) is not dict
            or not _duid(row.get("id"))
            or row.get("catalog_present") is not True
            or row["id"] in indexed
        ):
            _unavailable()
        indexed[row["id"]] = row
    visible = frozenset(indexed) & frozenset(selected_duids)
    options = []
    for identifier in visible:
        # A name ParishSoft staff made blank, overlong or odd is repaired for
        # display (and logged by DUID) rather than failing every Family's form.
        name = ministry_display_name(identifier, indexed[identifier].get("name"))
        options.append(MinistryOption(identifier, name))
    options.sort(key=lambda option: (option.name.casefold(), option.duid))
    memberships = {identifier: set() for identifier in member_duids}
    for row in roster:
        if type(row) is not dict or type(row.get("current")) is not bool:
            _unavailable()
        member = _source_key(row.get("member_key"))
        ministry = _source_key(row.get("ministry_key"))
        if member not in memberships:
            _unavailable()
        if row["current"] and ministry in visible and role_counts(row, inactive_roles):
            memberships[member].add(ministry)
    return MinistryInputs(
        tuple(options),
        tuple(
            (member, tuple(sorted(values)))
            for member, values in sorted(memberships.items())
        ),
    )


def _choices(value, allowed):
    """A set of exact offered DUIDs is serialized in deterministic numeric order."""
    if (
        type(value) is not list
        or len(value) > len(allowed)
        or any(not _duid(item) or item not in allowed for item in value)
        or len(value) != len(set(value))
    ):
        return None
    return sorted(value)


def other_household(payload, inputs, household):
    """Whether a form without the census was drawn with other Members than now.

    Such a form leaves out a Member whose reported move or death is open, so Staff
    marking the report Entered in ParishSoft, or undoing the mark, changes whom it
    has (#3336). The page sends one Ministry entry for each Member it has.
    ``household`` is the ``HouseholdComposition`` now. The answer only ever gets the
    Family a fresh form: a difference that no report explains, and malformed
    choices, are left to ``validate_ministry_answers``, which refuses them.
    """
    sent = payload.get("ministries") if type(payload) is dict else None
    sent = sent.get("members") if type(sent) is dict else None
    if inputs is None or type(sent) is not dict:
        return False
    now = {str(member) for member, _ in inputs.memberships} - household.terminal_members
    other = now ^ set(sent)
    return bool(other) and other <= household.reported_members


def validate_ministry_answers(payload, inputs, *, terminal_members, proposed_members):
    """Validate complete visible choices, never interpret hidden omissions here.

    Terminal/proposed identity sets come from the validated census aggregate,
    or retained server-owned terminal intent when census is disabled. The
    later derivation owner distinguishes an informed withdrawal
    from a request absent because its Ministry is hidden or its Member terminal.
    Disabled modules accept an empty object only and cannot create work.
    """
    if inputs is None:
        if type(payload) is not dict or payload:
            raise InvalidMinistryAnswers({"ministries": "This section is not enabled."})
        return {}
    if type(payload) is not dict or set(payload) != {"members", "proposed_members"}:
        raise InvalidMinistryAnswers({"ministries": "Review the Ministry section."})
    existing = {
        str(member): frozenset(values)
        for member, values in inputs.memberships
        if str(member) not in terminal_members
    }
    groups = {"members": set(existing), "proposed_members": set(proposed_members)}
    errors, result = {}, {"members": {}, "proposed_members": {}}
    offered = frozenset(option.duid for option in inputs.options)
    for group, identifiers in groups.items():
        entries = payload[group]
        if type(entries) is not dict or set(entries) != identifiers:
            errors[f"ministries.{group}"] = "Review the current household choices."
            continue
        for identifier in sorted(identifiers):
            entry, path = entries[identifier], f"ministries.{group}.{identifier}"
            names = {"join", "leave"} if group == "members" else {"join"}
            if type(entry) is not dict or set(entry) != names:
                errors[path] = "Review this person's Ministry choices."
                continue
            current = existing[identifier] if group == "members" else frozenset()
            normalized = {}
            for name in sorted(names):
                allowed = offered - current if name == "join" else current
                choices = _choices(entry[name], allowed)
                if choices is None:
                    errors[f"{path}.{name}"] = (
                        "Choose only currently offered Ministries."
                    )
                else:
                    normalized[name] = choices
            result[group][identifier] = normalized
    if errors:
        raise InvalidMinistryAnswers(errors)
    return result
