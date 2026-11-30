"""What a module declares about itself (modules spec, Manifest).

A module is a Python package that exposes one ``Manifest``; the core lists
it in the ``SYNC_MODULES`` setting (see ``registry``). ``check(manifest)``
refuses a manifest the core could not run or render, naming the module and
the problem, so a broken module is found at startup rather than on a page.

Credential slots (#2213) and the dataset producer check (#2214) are added
by the issues that own them.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from . import schema

NAME = re.compile(r"^[a-z][a-z0-9-]{0,48}[a-z0-9]$")
# Names no module may take: "core" owns Sync's own credential slots
# (``secrets.slots.CORE``), so a module called that would share them.
RESERVED = frozenset({"core"})


class ManifestError(ValueError):
    """A manifest the core refuses, with the module named in the message."""


@dataclass(frozen=True)
class Job:
    """One entry point of a module (jobs spec, Scheduling).

    ``schedule`` is the default schedule, in the scheduler's format
    (#2214); ``timeout`` and ``stall_timeout`` are seconds.
    """

    name: str
    title: str
    schedule: str
    timeout: int
    stall_timeout: int


@dataclass(frozen=True)
class Manifest:
    """A module's declaration.

    ``upgrades`` maps each older ``config_version`` to the function that
    turns a document of that version into one of the next version (a plain
    dict in, a plain dict out); there is one for every version from 1 to
    ``config_version - 1``. An upgrade function must carry every record's
    ``id`` through unchanged. ``dropped_collections`` acknowledges a
    collection a version removed, with its records: it maps the
    collection's name to the ``config_version`` that no longer has it as
    a collection (an upgrade that drops an unacknowledged collection's
    records fails; which keys were collections is recorded with each
    revision).
    ``consumes`` and ``produces`` are dataset names, used by the scheduler
    (#2214).
    """

    name: str
    title: str
    version: str
    description: str
    config_model: type[BaseModel]
    config_version: int = 1
    upgrades: Mapping[int, Callable[[dict], dict]] = field(default_factory=dict)
    dropped_collections: Mapping[str, int] = field(default_factory=dict)
    jobs: tuple[Job, ...] = ()
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()


def check(manifest: Manifest) -> schema.Node:
    """Refuse a manifest the core cannot run or render; return its schema.

    Raises ``ManifestError`` for a bad name, a missing or extra upgrade, a
    duplicate or malformed job, a config model with an unsupported field
    (``schema.SchemaError``), a bad ``dropped_collections`` entry, or
    defaults that do not validate or that repeat a record id (every
    module starts from its defaults, so they must be a valid document).
    """
    if not isinstance(manifest, Manifest):
        raise ManifestError(f"{manifest!r} is not a Manifest")
    name = manifest.name

    def refuse(problem: str) -> ManifestError:
        """The error for this module."""
        return ManifestError(f"Module {name!r}: {problem}")

    if not isinstance(name, str) or not NAME.match(name):
        raise refuse("the name must be 2-50 lowercase letters, digits or dashes")
    if name in RESERVED:
        raise refuse("the name is reserved for Sync itself")
    if not manifest.title or not manifest.version:
        raise refuse("the title and version are required")
    if not isinstance(manifest.config_version, int) or manifest.config_version < 1:
        raise refuse("config_version must be a whole number of at least 1")
    expected = set(range(1, manifest.config_version))
    if set(manifest.upgrades) != expected or not all(
        callable(step) for step in manifest.upgrades.values()
    ):
        raise refuse(
            f"upgrades must be functions for versions {sorted(expected) or 'none'}, "
            f"not {sorted(manifest.upgrades) or 'none'}"
        )
    jobs = [job.name for job in manifest.jobs]
    if len(jobs) != len(set(jobs)):
        raise refuse("two jobs have the same name")
    for job in manifest.jobs:
        if not NAME.match(job.name) or not job.schedule:
            raise refuse(f"job {job.name!r} needs a name and a schedule")
        if job.timeout <= 0 or job.stall_timeout <= 0:
            raise refuse(f"job {job.name!r} needs positive timeouts")
    try:
        tree = schema.read(manifest.config_model)
    except schema.SchemaError as error:
        raise refuse(str(error)) from error
    for dropped, removed_in in manifest.dropped_collections.items():
        # The name may live on as another kind of field (a list of
        # records that became a flag), but not as a collection.
        node = tree.child(dropped) if isinstance(dropped, str) else None
        if not isinstance(dropped, str) or (node and node.kind == "collection"):
            raise refuse(f"dropped collection {dropped!r} is still a collection")
        if not isinstance(removed_in, int) or not (
            2 <= removed_in <= manifest.config_version
        ):
            raise refuse(
                f"dropped collection {dropped!r} must name the config_version "
                f"that removed it (2 to {manifest.config_version})"
            )
    # Revision 1 is the defaults, so they meet the same record identity
    # rules as every saved document: ids unique across the whole document
    # (the same Record listed twice repeats its id), and unchanged by
    # validation. The ids are read before validating, which a "before"
    # validator could change in place.
    try:
        # Pydantic does not check defaults when it fills them in, so the
        # defaults (nested ones included) are dumped and validated as the
        # document a new module would store.
        defaults = manifest.config_model().model_dump(mode="json")
        before = schema.record_ids(defaults, tree)
        normalized = manifest.config_model.model_validate(defaults)
    except ValidationError as error:
        fields = [schema.titled(p, tree) for p in schema.plain_errors(error, tree)]
        raise refuse(
            "its config model's defaults are not a valid configuration "
            f"({', '.join(fields)})"
        ) from error
    # Each collection's own default is empty (schema.read), but a model
    # validator could still seed records while the defaults are built.
    seeded = [key for key, ids in before.items() if ids]
    if seeded:
        title = tree.child(seeded[0]).title
        raise refuse(
            f"its config model's defaults hold records ({title}); records are "
            "added, never defaulted"
        )
    problem = schema.record_problem(
        before, schema.record_ids(normalized.model_dump(mode="json"), tree)
    )
    if problem is not None:
        where, words = problem
        raise refuse(
            "its config model's defaults are not a valid configuration "
            f"({tree.child(where).title}: {words})"
        )
    return tree
