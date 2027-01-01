"""The check that every module passes: something its config refers to goes
missing, and the rule that uses it fails instead of finding it empty (modules
spec, Missing references; #2217).

``test_modules_missing.py`` runs ``check`` for every installed module, and
for each of its reference fields. So a module that is added to
``SYNC_MODULES`` needs a ``World`` in ``WORLDS``, and the test says so until
it has one.
"""

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from typing import NamedTuple
from unittest.mock import patch

from django.test import TestCase

from parishkit.sync import notify, worker
from parishkit.sync.jobs import queue
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.protocol import Event, Reader, Result
from parishkit.sync.modules import names, references, registry, schema
from parishkit.sync.modules.models import ConfigRevision, EntityName, ModuleState
from parishkit.sync.modules.references import Use

from .fake_module import missing as fake
from .planned_jobs import NOW
from .revisions import plant_revision


@dataclass(frozen=True)
class World:
    """What a module's job works on, made up.

    ``documents`` are settings for it. In each, the first record is the one
    whose references are taken away, one by one, and another follows that
    shares none of them. Together the first records fill every reference
    field that the module has: each variant of a union, and each list.
    ``prepare`` makes the services and the data hold everything and work, such
    that there is something to change for each record. ``take_away`` removes
    one entity as the service would. ``refuse`` makes the service refuse
    whatever is asked about it, as for an account without the right to, and
    ``fail`` makes it break down then; neither is asked about ParishSoft, which
    jobs read from a dataset. ``changed`` says for which records anything was
    changed.
    """

    documents: tuple[dict, ...]
    prepare: Callable[[], None]
    take_away: Callable[[Use], None]
    refuse: Callable[[Use], None]
    fail: Callable[[Use], None]
    changed: Callable[[], set[str]]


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


def first_of(document: dict, tree: schema.Node) -> Iterator[tuple[str, tuple, Use]]:
    """The references of each collection's first record: the record's id, the
    field's path and the reference."""
    for child in tree.children:
        if child.kind == "collection" and document.get(child.name):
            record = document[child.name][0]
            for path, use in filled(record, child.item, (child.name,)):
                yield record["id"], path, use


class Outcome(NamedTuple):
    """How one job ended, for which records it changed anything, what is then
    stored as missing and how many messages the administrators got."""

    state: State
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
            data = pipe.read()
    reader = Reader(lambda problem: None)
    events = reader.feed(data)
    reader.close()
    return status, events, reader.result


def check(module: str, world: World) -> None:
    """Take away each thing that ``module`` refers to, one at a time, and
    check for each of its jobs that the rule changes nothing, the others run
    and the step fails. A service that only refuses or breaks down about it
    makes nothing missing."""
    tree = registry.tree(module)
    ModuleState.objects.update_or_create(module=module, defaults={"enabled": True})
    jobs = [job.name for job in registry.get(module).jobs]
    seen = set()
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
        for record, path, use in first_of(document, tree):
            seen.add(path)
            at = f"{'.'.join(path)} ({references.numbered(use)})"
            for job in jobs:
                every = usual[job].changed
                take_away(module, job, world, document, record, use, every, at)
                if references.KINDS[use.kind].where != "ParishSoft":
                    for trouble in (world.refuse, world.fail):
                        spoil = partial(trouble, use)
                        found = run(module, job, world, document, spoil)
                        where = f"{job}: {at}, {trouble.__name__}"
                        assert record not in found.changed, f"{where}: changed"
                        assert not found.missing, f"{where}: stored as missing"
                        assert not found.messages, f"{where}: a message was sent"
    assert seen == set(paths(tree)), "a document fills every reference field"


def take_away(module, job, world, document, record, use, every, at) -> None:
    """Run a job without ``use``, which ``record`` refers to. ``every`` holds
    the records for which it changes something otherwise."""
    found = run(module, job, world, document, lambda: world.take_away(use))
    at = f"{job}: {at} missing"
    assert not found.crashed, f"{at}: {found.reason}"
    assert record not in found.changed, f"{at}: its rule changed something"
    assert found.changed == every - {record}, f"{at}: the others stopped"
    if record not in every:
        return  # nothing to do with the record, as far as anyone can see
    assert found.state == State.FAILED, f"{at}: the step didn't fail"
    assert references.numbered(use) in found.reason, f"{at}: the ID isn't named"
    assert "It is used by " in found.reason, f"{at}: the rule isn't named"
    if references.KINDS[use.kind].where != "ParishSoft":
        assert found.missing == {use}, f"{at}: it isn't stored"
        assert found.messages == 1, f"{at}: no message, or more than one"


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
)

# By the module's path in ``SYNC_MODULES``. Each module adds its own.
WORLDS = {f"{fake.HERE}.GROUPS": GROUPS}
