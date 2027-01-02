"""The check that every module passes: something its config refers to goes
missing, and the rule that uses it fails instead of finding it empty (modules
spec, Missing references; #2217).

``test_modules_missing.py`` runs ``check`` for every installed module, and
for each of its reference fields. So a module that is added to
``SYNC_MODULES`` needs a ``World`` in ``WORLDS``, and the test says so until
it has one.
"""

import dataclasses
import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

import pytest
from django.test import TestCase

from parishkit.parishsoft import RosterChoice
from parishkit.sync import notify, worker
from parishkit.sync.calendar_reservations import google, trial
from parishkit.sync.calendar_reservations import job as reservations
from parishkit.sync.jobs import graph, queue
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.protocol import Event, Reader, Result
from parishkit.sync.modules import names, references, registry, schema
from parishkit.sync.modules.models import ConfigRevision, EntityName, ModuleState
from parishkit.sync.modules.references import Use
from parishkit.sync.parishsoft import data

from . import calendar_rooms as bookings
from .fake_module import missing as fake
from .fake_module import parish
from .planned_jobs import NOW
from .revisions import plant_revision
from .test_calendar_decide import NOW as MARCH
from .test_calendar_google import in_googles_place
from .test_google_calendar import error, made_up_credential


@dataclass(frozen=True)
class World:
    """What a module's job works on, made up.

    ``documents`` are settings for it. In each, the references of the first
    record are taken away, one by one, and those of every other that fills the
    same target (``together``). Another record follows that shares none of them
    and fills another target. Together the first records fill every reference
    field that the module has: each variant of a union, and each list.
    ``prepare`` makes the services and the data hold everything and work, such
    that there is something to change for each record. ``take_away`` removes
    one entity as the service would. ``refuse`` makes the service refuse
    whatever is asked about it, as for an account without the right to, and
    ``fail`` makes it break down then; neither is asked about ParishSoft, which
    jobs read from a dataset. ``changed`` says for which records anything was
    changed. ``around`` holds for the whole check, for a service that has to
    be started and stopped.

    ``leave_out`` has the ParishSoft download not ask for one roster, as if the
    rule had been saved while it ran, and ``spoil`` has one name nobody whom
    ParishSoft lists (``data.Unusable``): a module that reads that data needs both.
    ``together`` names the records that fill the same target as a document's
    first one, itself included: none of them may change anything once one can't
    be used. In one document at least there are two such records. A module that
    can't have two says in ``one_each`` why not, and then needs no ``together``.
    """

    documents: tuple[dict, ...]
    prepare: Callable[[], None]
    take_away: Callable[[Use], None]
    refuse: Callable[[Use], None]
    fail: Callable[[Use], None]
    changed: Callable[[], set[str]]
    around: Callable[[], AbstractContextManager] = nullcontext
    leave_out: Callable[[Use], None] | None = None
    spoil: Callable[[Use], None] | None = None
    together: Callable[[str], set[str]] | None = None
    one_each: str = ""

    def beside(self, record: str) -> set[str]:
        """The records that fill the same target as this one, itself included."""
        return self.together(record) if self.together else {record}


def paths(node: schema.Node, path: tuple = ()) -> Iterator[tuple]:
    """Every reference field under ``node``, by the names on the way to it,
    a union's variants included."""
    if node.kind == "reference":
        yield path
    if node.item is not None:
        yield from paths(node.item, path)
    for child in node.children:
        yield from paths(child, (*path, child.name))
    for name, variant in node.variants.items():
        yield from paths(variant, (*path, name))


def filled(value, node: schema.Node, path: tuple = ()) -> Iterator[tuple[tuple, Use]]:
    """Every reference that ``value`` holds, each with its field's path."""
    if value is None:
        return
    if node.kind == "reference":
        yield path, Use(node.reference, value)
    elif node.item is not None:
        for item in value:
            yield from filled(item, node.item, path)
    elif node.kind == "union":
        variant = schema.variant_of(node, value)
        name = next(name for name, one in node.variants.items() if one is variant)
        yield from filled(value, variant, (*path, name))
    else:
        for child in node.children:
            yield from filled(value.get(child.name), child, (*path, child.name))


def first_of(
    document: dict, tree: schema.Node, world: World
) -> Iterator[tuple[str, tuple, Use]]:
    """The references of each collection's first record, and of those that fill
    the same target: the record's id, the field's path and the reference."""
    for child in tree.children:
        if child.kind == "collection" and document.get(child.name):
            beside = world.beside(document[child.name][0]["id"])
            for record in document[child.name]:
                if record["id"] in beside:
                    for path, use in filled(record, child.item, (child.name,)):
                        yield record["id"], path, use


class Outcome(NamedTuple):
    """How one job ended, for which records it changed anything, what is then
    stored as missing and how many messages the administrators got."""

    state: State
    summary: str
    reason: str
    crashed: bool
    changed: set[str]
    missing: frozenset[Use]
    messages: int


def run(module: str, job: str, world: World, document: dict, spoil=None) -> Outcome:
    """Run one of the module's jobs with these settings, after the jobs that
    make its data, once ``spoil`` has done its harm to a world in which
    everything is there."""
    manifest, tree = registry.get(module), registry.tree(module)
    uses = set(schema.references_in(document, tree))
    EntityName.objects.all().delete()
    names.register(uses)
    newest = ConfigRevision.objects.filter(module=module).first()
    plant_revision(
        module=module,
        number=newest.number + 1 if newest else 1,
        actor="pat@example.org",
        config_version=manifest.config_version,
        document=document,
        kind="save",
        collections=[],
    )
    world.prepare()
    if spoil:
        spoil()
    queue.run_now(JobKey(module, job), "pat@example.org", NOW)
    with (
        patch.object(notify, "send") as send,
        TestCase.captureOnCommitCallbacks(execute=True),
    ):
        while step := queue.start_next(NOW, 1):
            _, _, said = perform(step)
            queue.finish(step, State(said.status), NOW, reason=said.reason)
    checked = references.broken(uses)
    return Outcome(
        State(said.status),  # the job's own, which runs last
        said.summary,
        said.reason,
        said.crashed,
        world.changed(),
        checked.missing if checked else frozenset(),
        send.call_count,
    )


def perform(step) -> tuple[int, list[Event], Result]:
    """Run a started step with the worker's own code, in this process: its
    exit status, events and result."""
    out, into = os.pipe()
    try:
        status = worker.run(step.pk, worker.Pipe(into), worker.Term())
    finally:
        os.close(into)
        with os.fdopen(out, "rb") as pipe:
            said = pipe.read()
    reader = Reader(lambda problem: None)
    events = reader.feed(said)
    reader.close()
    return status, events, reader.result


def check(module: str, world: World) -> None:
    """Check the module in its world; see ``check_within``."""
    with world.around():
        check_within(module, world)


def check_within(module: str, world: World) -> None:
    """Take away each thing that ``module`` refers to, one at a time, and
    check for each of its jobs that the rule changes nothing, the others run
    and the step fails. A service that only refuses or breaks down about it
    makes nothing missing. A roster that the ParishSoft download wasn't asked
    for changes nothing either, and fails nothing. One that can't be used changes
    nothing and fails the step."""
    tree = registry.tree(module)
    jobs = [job.name for job in registry.get(module).jobs]
    for needed in graph.plan([JobKey(module, job) for job in jobs]):
        ModuleState.objects.update_or_create(
            module=needed.module, defaults={"enabled": True}
        )
    reads = data.DATASET in registry.get(module).consumes
    assert not reads or world.leave_out, "it reads ParishSoft data: needs leave_out"
    assert not reads or world.spoil, "it reads ParishSoft data: needs spoil"
    assert bool(world.together) != bool(world.one_each), (
        "two records for one target, or why there can't be"
    )
    seen, most = set(), 1
    for document in world.documents:
        everything = {
            record["id"]
            for child in tree.children
            if child.kind == "collection"
            for record in document.get(child.name, [])
        }
        # Else a job that stops at the first would pass.
        assert len(everything) >= 2, "a document has at least two records"
        usual = {job: run(module, job, world, document) for job in jobs}
        for job, outcome in usual.items():
            assert outcome.state == State.SUCCEEDED, f"{job}: {outcome.reason}"
        # Else one that does nothing at all would.
        changed = set().union(*(outcome.changed for outcome in usual.values()))
        assert changed == everything, "nothing missing: every record changes"
        for record, path, use in first_of(document, tree, world):
            seen.add(path)
            most = max(most, len(world.beside(record) & everything))
            at = f"{'.'.join(path)} ({references.numbered(use)})"
            for job in jobs:
                every = usual[job].changed
                take_away(module, job, world, document, record, use, every, at)
                if reads and references.KINDS[use.kind].where == "ParishSoft":
                    leave_out(module, job, world, document, record, use, every, at)
                    unusable(module, job, world, document, record, use, every, at)
                if references.KINDS[use.kind].where != "ParishSoft":
                    for trouble in (world.refuse, world.fail):
                        spoil = partial(trouble, use)
                        found = run(module, job, world, document, spoil)
                        where = f"{job}: {at}, {trouble.__name__}"
                        beside = world.beside(record)
                        assert not beside & found.changed, f"{where}: changed"
                        assert not found.missing, f"{where}: stored as missing"
                        assert not found.messages, f"{where}: a message was sent"
    assert seen == set(paths(tree)), "a document fills every reference field"
    assert most > 1 or world.one_each, "no two records fill one target"


def take_away(module, job, world, document, record, use, every, at) -> None:
    """Run a job without ``use``, which ``record`` refers to. ``every`` holds
    the records for which it changes something otherwise."""
    found = run(module, job, world, document, lambda: world.take_away(use))
    at = f"{job}: {at} missing"
    assert not found.crashed, f"{at}: {found.reason}"
    assert_left_alone(found, world.beside(record), every, at)
    if record not in every:
        return  # nothing to do with the record, as far as anyone can see
    assert found.state == State.FAILED, f"{at}: the step didn't fail"
    assert references.numbered(use) in found.reason, f"{at}: the ID isn't named"
    assert "It is used by " in found.reason, f"{at}: the rule isn't named"
    if references.KINDS[use.kind].where != "ParishSoft":
        assert found.missing == {use}, f"{at}: it isn't stored"
        assert found.messages == 1, f"{at}: no message, or more than one"


def assert_left_alone(found: Outcome, records: set[str], every, at) -> None:
    """Nothing was changed for these records, and all was for the others."""
    assert not records & found.changed, f"{at}: its rule changed something"
    assert found.changed == every - records, f"{at}: the others stopped"


def leave_out(module, job, world, document, record, use, every, at) -> None:
    """Run a job whose download wasn't asked for ``use``, and so can't tell
    what is in it. The administrator reads that in the summary."""
    found = run(module, job, world, document, lambda: world.leave_out(use))
    at = f"{job}: {at} not loaded"
    assert found.state == State.SUCCEEDED, f"{at}: {found.reason}"
    assert_left_alone(found, world.beside(record), every, at)
    if record in every:
        (words,) = data.left_alone(1)
        assert words in found.summary, f"{at}: the summary doesn't say so"


def unusable(module, job, world, document, record, use, every, at) -> None:
    """Run a job on data in which ``use`` is there and names only strangers. Taken
    for empty, it would remove everyone."""
    found = run(module, job, world, document, lambda: world.spoil(use))
    at = f"{job}: {at} unusable"
    assert not found.crashed, f"{at}: {found.reason}"
    assert_left_alone(found, world.beside(record), every, at)
    if record in every:
        assert found.state == State.FAILED, f"{at}: the step didn't fail"
        words = f"{references.numbered(use)} "
        assert words in found.reason and data.Unusable.why in found.reason, (
            f"{at}: the reason doesn't say so: {found.reason}"
        )
        assert "It is used by " in found.reason, f"{at}: the rule isn't named"


# ---- The modules' worlds -----------------------------------------------------


def prepare_groups() -> None:
    """Everything is there, and no group has the right members."""
    fake.ROSTERS.update(
        ps_ministry={1: {"zoe@example.org"}, 2: {"yan@example.org"}, 3: set()},
        ps_member_workgroup={11: {"xia@example.org"}, 12: {"wim@example.org"}},
    )
    fake.UPSTREAM.clear()
    fake.UPSTREAM.update(choir={"old@example.org"}, ushers={"old@example.org"})
    fake.WRITTEN.clear()
    fake.TROUBLE.clear()


def take_from_groups(use: Use) -> None:
    """Remove one ministry, workgroup or group."""
    held = fake.UPSTREAM if use.kind == "google_group" else fake.ROSTERS[use.kind]
    del held[use.id]


def refuse_group(use: Use) -> None:
    """The account may not see the group."""
    fake.TROUBLE[use.id] = PermissionError("403")


def fail_group(use: Use) -> None:
    """The service is down when it is asked about the group."""
    fake.TROUBLE[use.id] = TimeoutError("504")


def a_rule(record: str, group: str, *sources: dict) -> dict:
    """One rule of the groups module, as it is stored."""
    return {
        "id": record,
        "group": group,
        "enabled": True,
        "notify": "",
        "sources": list(sources),
    }


GROUPS = World(
    documents=(
        {
            "leader_roles": [],
            "rules": [
                a_rule(
                    "r1",
                    "choir",
                    {"type": "ministries", "ministries": [1, 2]},
                    {"type": "workgroup", "base": 11, "leaders": [12]},
                ),
                # A ministry that exists and has nobody in it is no fault.
                a_rule("r2", "ushers", {"type": "ministries", "ministries": [3]}),
            ],
        },
    ),
    prepare=prepare_groups,
    take_away=take_from_groups,
    refuse=refuse_group,
    fail=fail_group,
    changed=lambda: set(fake.WRITTEN),
    one_each="Nobody writes two rules for one group of this made-up service.",
)


def prepare_choirs() -> None:
    """A parish in which each rule brings somebody, and a download that asks
    for what the rules name."""
    parish.confirm()
    parish.ANSWERS.clear()
    parish.ANSWERS.update(parish.answers())
    parish.CHOICE = RosterChoice(
        ministries={300, 301, 302}, member_workgroups={200, 201}
    )
    parish.FILLED.clear()
    parish.WRITTEN.clear()


LISTS = {
    "ps_ministry": ("ministry/type/list", "ministries"),
    "ps_member_workgroup": ("members/workgroup/lookup/list", "member_workgroups"),
}


def take_from_parish(use: Use) -> None:
    """ParishSoft's list doesn't have it any more."""
    held = parish.ANSWERS[LISTS[use.kind][0]]
    held[:] = [each for each in held if each["id"] != use.id]


def leave_out_of_parish(use: Use) -> None:
    """The download isn't asked for it."""
    name = LISTS[use.kind][1]
    left = getattr(parish.CHOICE, name) - {use.id}
    parish.CHOICE = dataclasses.replace(parish.CHOICE, **{name: left})


def spoil_in_parish(use: Use) -> None:
    """It names three people, and ParishSoft lists none of them. Another of its
    kind names somebody known, or the whole download would fail."""
    endpoint = {
        "ps_ministry": "ministry/{}/minister/list",
        "ps_member_workgroup": "members/workgroup/{}/list",
    }[use.kind]
    parish.ANSWERS[endpoint.format(use.id)] = [
        parish.term(number, "", "2000-01-01") for number in (97, 98, 99)
    ]


CHOIRS = World(
    documents=(
        {
            "rules": [
                {
                    "id": "r1",
                    "choir": "morning",
                    "ministries": [300],
                    "workgroups": [200],
                },
                # It adds to the same choir, and must wait for the first.
                {
                    "id": "r2",
                    "choir": "morning",
                    "ministries": [],
                    "workgroups": [201],
                },
                # Nobody is in that ministry, which is no fault.
                {"id": "r3", "choir": "evening", "ministries": [302], "workgroups": []},
            ]
        },
    ),
    prepare=prepare_choirs,
    take_away=take_from_parish,
    refuse=take_from_parish,  # never asked about ParishSoft
    fail=take_from_parish,
    changed=lambda: set(parish.WRITTEN),
    leave_out=leave_out_of_parish,
    spoil=spoil_in_parish,
    together=lambda record: {"r1", "r2"},
)


class Calendars:
    """The calendar reservations module's world: a made-up Google with two
    rooms, and an invitation that waits in each."""

    DOCUMENT = bookings.settings_of()

    @contextmanager
    def around(self) -> Iterator[None]:
        """Google's stand-in, the time of its events, and no waits."""
        with in_googles_place() as server, pytest.MonkeyPatch.context() as patch:
            patch.setattr(reservations, "timezone", SimpleNamespace(now=lambda: MARCH))
            patch.setattr(google.time, "sleep", lambda seconds: None)
            patch.setattr(trial, "TRIAL", False)  # it answers in two rooms
            self.rooms = bookings.connected(server, made_up_credential())
            yield

    def prepare(self) -> None:
        """One waits in each room, and all is well."""
        for calendar in (bookings.HALL, bookings.LIBRARY):
            self.rooms.held[calendar] = []
            self.rooms.book(calendar, "choir")
        self.rooms.server.first.clear()
        self.rooms.server.changes.clear()

    def take_away(self, use: Use) -> None:
        """Google has no such calendar any more."""
        del self.rooms.held[use.id]

    def answers_with(self, use: Use, *answer) -> None:
        """Whatever is asked about the calendar gets this answer."""
        for asked in ("", "/events", "/events/choir"):
            self.rooms.server.first[f"calendars/{use.id}{asked}"] = [answer] * 20

    def refuse(self, use: Use) -> None:
        """The account may not see the calendar."""
        self.answers_with(use, *error(403, "forbidden"))

    def fail(self, use: Use) -> None:
        """Google is down when it is asked about the calendar."""
        self.answers_with(use, 503, "")

    def changed(self) -> set[str]:
        """The records, which ``settings_of`` names after the calendars."""
        return {calendar.split("@")[0] for calendar, _, _ in self.rooms.answers}


CALENDARS = Calendars()

# By the module's path in ``SYNC_MODULES``. Each module adds its own.
WORLDS = {
    f"{fake.HERE}.GROUPS": GROUPS,
    f"{parish.HERE}.CHOIRS": CHOIRS,
    "parishkit.sync.calendar_reservations.manifest.MANIFEST": World(
        documents=(CALENDARS.DOCUMENT,),
        prepare=CALENDARS.prepare,
        take_away=CALENDARS.take_away,
        refuse=CALENDARS.refuse,
        fail=CALENDARS.fail,
        changed=CALENDARS.changed,
        around=CALENDARS.around,
        one_each="The settings list a calendar once.",
    ),
}
