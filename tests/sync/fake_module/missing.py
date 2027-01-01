"""A made-up module that keeps groups in step, written as a real one would be
(#2217): a rule that refers to something missing is left alone, and the job
goes on with the next. The other modules here do it wrong, each in its own
way, to show that ``references_gone.check`` finds them out.

``ROSTERS`` stands for the ParishSoft data (#2219) and ``UPSTREAM`` for
Google. All names and addresses are made up.
"""

import dataclasses
from collections.abc import Mapping

from parishkit.sync.jobs.context import Context, MissingReference
from parishkit.sync.modules.manifest import Job

from . import planned

HERE = "sync.fake_module.missing"
# The people in each ministry and workgroup, by kind and ID.
ROSTERS: dict[str, dict[int, set[str]]] = {}
# The members of each group, and the rules for which one was written.
UPSTREAM: dict[str, set[str]] = {}
WRITTEN: list[str] = []
# What the service answers with when it is asked about a group, if it can't say.
TROUBLE: dict[str, Exception] = {}


class Rosters(Mapping):
    """The ministries or workgroups by ID, as the function that rebuilds the
    ParishSoft data must give them (modules spec, Missing references)."""

    def __init__(self, kind: str):
        self._kind, self._held = kind, ROSTERS[kind]

    def __getitem__(self, entity_id: int) -> set[str]:
        """Who is in it. ``Mapping.get`` comes here too, and catches only a
        ``KeyError``."""
        if entity_id not in self._held:
            raise MissingReference(self._kind, entity_id)
        return self._held[entity_id]

    def __iter__(self):
        """Their IDs."""
        return iter(self._held)

    def __len__(self) -> int:
        """How many there are."""
        return len(self._held)

    def __contains__(self, entity_id) -> bool:
        """Whether there is such a one, for a job that wants to know."""
        return entity_id in self._held


class NoSuchGroup(Exception):
    """What the made-up service raises for an unknown group."""


def no_such_group(error: Exception) -> bool:
    """Whether the service says so with this error."""
    return isinstance(error, NoSuchGroup)


def members_of(group: str) -> set[str]:
    """Who the service says is in a group."""
    if group in TROUBLE:
        raise TROUBLE[group]
    if group not in UPSTREAM:
        raise NoSuchGroup
    return UPSTREAM[group]


def wanted(rule, ministries, workgroups) -> set[str]:
    """Everyone that a rule's sources name."""
    found: set[str] = set()
    for source in rule.sources:
        if source.type == "ministries":
            found |= set().union(*(ministries.get(one) for one in source.ministries))
        else:
            base = [source.base] if source.base else []
            found |= set().union(*(workgroups[one] for one in base + source.leaders))
    return found


def write(ctx: Context, rule, people: set[str]) -> None:
    """Make a group hold ``people``."""
    if not ctx.preview:
        UPSTREAM[rule.group] = people
        WRITTEN.append(rule.id)
    ctx.count(updated=1)


def sync_rule(ctx: Context, rule, gone=no_such_group) -> None:
    """One rule: read everything it needs, and only then write."""
    people = wanted(rule, Rosters("ps_ministry"), Rosters("ps_member_workgroup"))
    with ctx.looking_up("google_group", rule.group, gone=gone):
        members_of(rule.group)
    write(ctx, rule, people)


def sync_groups(ctx: Context) -> str:
    """As a module should: each rule by itself."""
    for rule in ctx.config.rules:
        try:
            sync_rule(ctx, rule)
        except MissingReference:
            ctx.count(errors=1)
        except OSError:
            ctx.count(errors=1)  # the service refused it, or is down
    return "Updated the groups."


def sync_recklessly(ctx: Context) -> str:
    """Wrong: what is missing counts as empty, so people are removed."""
    for rule in ctx.config.rules:
        people = wanted(
            rule,
            {one: ROSTERS["ps_ministry"].get(one, set()) for one in range(1, 100)},
            {one: ROSTERS["ps_member_workgroup"].get(one, set()) for one in range(100)},
        )
        write(ctx, rule, people)
    return "Updated the groups."


def sync_timidly(ctx: Context) -> str:
    """Wrong: the first rule with something missing ends the job."""
    for rule in ctx.config.rules:
        sync_rule(ctx, rule)
    return "Updated the groups."


def sync_silently(ctx: Context) -> str:
    """Wrong: it asks with ``in``, skips the rule and says nothing."""
    held = {**ROSTERS["ps_ministry"], **ROSTERS["ps_member_workgroup"]}
    for rule in ctx.config.rules:
        needed = [
            one
            for source in rule.sources
            for one in (
                source.ministries
                if source.type == "ministries"
                else [source.base, *source.leaders]
            )
        ]
        if all(one in held for one in needed) and rule.group in UPSTREAM:
            sync_rule(ctx, rule)
    return "Updated the groups."


def sync_credulously(ctx: Context) -> str:
    """Wrong: whatever the service answers counts as "no such group"."""
    for rule in ctx.config.rules:
        try:
            sync_rule(ctx, rule, gone=lambda error: True)
        except MissingReference:
            ctx.count(errors=1)
    return "Updated the groups."


def made(*runs: str):
    """The planned Google Groups module with jobs that run, and without the
    dataset that its data would come from."""
    jobs = [
        Job(f"sync{number or ''}", "Sync", "every 1h", 600, 120, f"{HERE}.{run}")
        for number, run in enumerate(runs)
    ]
    return dataclasses.replace(planned.GROUPS, jobs=tuple(jobs), consumes=())


GROUPS = made("sync_groups")
RECKLESS = made("sync_recklessly")
TIMID = made("sync_timidly")
SILENT = made("sync_silently")
CREDULOUS = made("sync_credulously")
SECOND_RECKLESS = made("sync_groups", "sync_recklessly")
