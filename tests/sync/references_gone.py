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

from parishkit.sync import worker
from parishkit.sync.jobs import queue
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.protocol import Event, Reader, Result
from parishkit.sync.modules import references, registry, schema
from parishkit.sync.modules.models import ModuleState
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
    ``prepare`` makes the services and the data hold everything, such that
    the job has something to change for each record. ``take_away`` removes
    one entity as the service would, and ``changed`` says for which records
    the job changed anything.
    """

    documents: tuple[dict, ...]
    prepare: Callable[[], None]
    take_away: Callable[[Use], None]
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


def run(module: str, number: int, document: dict) -> tuple[State, str]:
    """Run the module's first job with these settings, after the jobs that
    make its data: how its step ended, and the reason."""
    manifest = registry.get(module)
    plant_revision(
        module=module,
        number=number,
        actor="pat@example.org",
        config_version=manifest.config_version,
        document=document,
        kind="save",
        collections=[],
    )
    queue.run_now(JobKey(module, manifest.jobs[0].name), "pat@example.org", NOW)
    while step := queue.start_next(NOW, 1):
        _, _, said = perform(step)
        assert not said.crashed, said.reason
        queue.finish(step, State(said.status), NOW, reason=said.reason)
    return State(said.status), said.reason  # the module's own, which runs last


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
    check that its rule changes nothing, the others run and the step fails."""
    tree = registry.tree(module)
    ModuleState.objects.update_or_create(module=module, defaults={"enabled": True})
    number, seen = 0, set()
    for document in world.documents:
        number += 1
        world.prepare()
        everything = {
            record["id"]
            for child in tree.children
            if child.kind == "collection"
            for record in document.get(child.name, [])
        }
        # Else a job that does nothing at all would pass.
        assert run(module, number, document) == (State.SUCCEEDED, "")
        assert world.changed() == everything, "nothing missing: every record changes"
        for record, path, use in first_of(document, tree):
            seen.add(path)
            number += 1
            world.prepare()
            world.take_away(use)
            state, reason = run(module, number, document)
            at = f"{'.'.join(path)} ({references.numbered(use)}) missing"
            assert record not in world.changed(), f"{at}: its rule changed something"
            assert world.changed() == everything - {record}, f"{at}: the others stopped"
            assert state == State.FAILED, f"{at}: the step didn't fail"
            assert references.numbered(use) in reason, f"{at}: the ID isn't named"
            assert "It is used by " in reason, f"{at}: the rule isn't named"
    assert seen == set(paths(tree)), "a document fills every reference field"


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


def take_from_groups(use: Use) -> None:
    """Remove one ministry, workgroup or group."""
    held = fake.UPSTREAM if use.kind == "google_group" else fake.ROSTERS[use.kind]
    del held[use.id]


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
    changed=lambda: set(fake.WRITTEN),
)

# By the module's path in ``SYNC_MODULES``. Each module adds its own.
WORLDS = {f"{fake.HERE}.GROUPS": GROUPS}
