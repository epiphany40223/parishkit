"""What a module declares about itself (modules spec, Manifest).

A module is a Python package that exposes one ``Manifest``; the core lists
it in the ``SYNC_MODULES`` setting (see ``registry``). ``check(manifest)``
refuses a manifest the core could not run or render, naming the module and
the problem, so a broken module is found at startup rather than on a page.

What one manifest can't show alone, each dataset's single producer, is
checked once all are loaded (``check_datasets``).
"""

import keyword
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter

from pydantic import BaseModel, ValidationError

from parishkit.sync.jobs.schedule import BadSchedule, parse
from parishkit.sync.secrets.slots import CORE_SLOTS, Slot

from . import references, schema

NAME = re.compile(r"^[a-z][a-z0-9-]{0,48}[a-z0-9]$")
# A credential slot ("google.directory") or a dataset ("parishsoft.people"):
# lowercase words with dots between them. Both become keys, and a dataset a
# file's name, so neither holds a slash.
DOTTED = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z0-9_-]+)*$")
DOTTED_MAX = 100  # ``SlotBinding.slot``'s length
# A job's ``run``: "package.module.function".
CALLABLE = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)+$", re.ASCII)
MAX_TIMEOUT = 24 * 60 * 60
# Names no module may take: "core" owns Sync's own credential slots
# (``secrets.slots.CORE``), so a module called that would share them.
RESERVED = frozenset({"core"})


class ManifestError(ValueError):
    """A manifest the core refuses, with the module named in the message."""


@dataclass(frozen=True)
class Job:
    """One entry point of a module (jobs spec, Scheduling).

    ``schedule`` is the default schedule, in one of the forms
    ``jobs.schedule`` reads, such as "every 1h", or None for the job of a
    module that produces a dataset: it runs when another job needs its data,
    or when a person asks. ``timeout`` and
    ``stall_timeout`` are whole seconds, at most a day, and the stall is no
    longer than the whole. ``run`` is the dotted path of the function that
    does the work. It is a name, not the function, so the portal never loads
    a job's code: only the job's own process imports it, and the module's own
    test, which shows that the name is right.
    """

    name: str
    title: str
    schedule: str | None
    timeout: int
    stall_timeout: int
    run: str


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
    ``jobs`` has at least one; Preview runs the first. ``consumes`` and
    ``produces`` are dataset names, used by the scheduler (#2214); a module
    that produces one has exactly one job, whose run makes it and which has
    no schedule.
    ``credentials`` are the slots the administrator fills on the
    Credentials page (``secrets.slots``), by the name a job asks for, and
    ``core_credentials`` the names of Sync's own slots (``CORE_SLOTS``) that
    its jobs use as well, such as "parishsoft".
    ``lookups`` names, for each kind of reference (``references.KINDS``) that
    its config can hold, which of ``credentials`` the pages ask that service
    with (``lookups``): ``{"calendar": "google"}``. ParishSoft's kinds are
    left out, as they use Sync's own slot.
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
    credentials: Mapping[str, Slot] = field(default_factory=dict)
    core_credentials: tuple[str, ...] = ()
    lookups: Mapping[str, str] = field(default_factory=dict)


def text(value) -> bool:
    """Whether ``value`` is words to show: text that isn't blank."""
    return isinstance(value, str) and bool(value.strip())


def callable_path(value) -> bool:
    """Whether ``value`` has the form of a function's dotted path. No part
    may be a word Python keeps for itself, which no import could name."""
    return (
        isinstance(value, str)
        and CALLABLE.fullmatch(value) is not None
        and not any(map(keyword.iskeyword, value.split(".")))
    )


def dotted(name) -> bool:
    """Whether ``name`` can name a credential slot or a dataset."""
    return (
        isinstance(name, str)
        and len(name) <= DOTTED_MAX
        and DOTTED.fullmatch(name) is not None
    )


def seconds(value) -> bool:
    """Whether ``value`` is a timeout: whole seconds, up to a day."""
    return type(value) is int and 0 < value <= MAX_TIMEOUT


def job_problem(job) -> str:
    """Why a job can't be scheduled or run, or "". Its ``run`` is checked
    for form only: importing it here would load its code in the portal."""
    if not isinstance(job, Job):
        return f"{job!r} is not a Job"
    if (
        not isinstance(job.name, str)
        or not NAME.fullmatch(job.name)
        or not text(job.title)
        or not (job.schedule is None or text(job.schedule))
    ):
        return f"job {job.name!r} needs a name, a title and a schedule"
    try:
        if job.schedule is not None:
            parse(job.schedule)
    except BadSchedule as error:
        return f"job {job.name!r}: {error}"
    if not seconds(job.timeout) or not seconds(job.stall_timeout):
        return f"job {job.name!r} needs timeouts of 1 to {MAX_TIMEOUT} whole seconds"
    if job.stall_timeout > job.timeout:
        return f"job {job.name!r} has a stall timeout longer than its timeout"
    if not callable_path(job.run):
        return f"job {job.name!r} needs run, its function's dotted path"
    return ""


def declaration_problem(manifest: Manifest) -> str:
    """Why a manifest's jobs, datasets or credential slots can't be used, or
    ""."""
    if not isinstance(manifest.jobs, (tuple, list)) or not manifest.jobs:
        return "jobs must be a tuple of at least one Job"
    for problem in map(job_problem, manifest.jobs):
        if problem:
            return problem
    names = [job.name for job in manifest.jobs]
    if len(names) != len(set(names)):
        return "two jobs have the same name"
    for key in ("consumes", "produces"):
        sets = getattr(manifest, key)
        # A bare string would be read as a tuple of its letters.
        if not isinstance(sets, (tuple, list)) or not all(map(dotted, sets)):
            return f"{key} must be a tuple of dataset names"
        if len(sets) != len(set(sets)):
            return f"{key} names the same dataset twice"
    if manifest.produces and len(manifest.jobs) != 1:
        return "a module that produces a dataset needs exactly one job"
    for job in manifest.jobs:
        if manifest.produces and job.schedule is not None:
            return (
                f"job {job.name!r} makes a dataset, so it can't have a schedule: "
                "it runs when another job needs its data"
            )
        if not manifest.produces and job.schedule is None:
            return f"job {job.name!r} needs a schedule"
    if not isinstance(manifest.credentials, Mapping):
        return "credentials must map each slot's name to a Slot"
    for name, slot in manifest.credentials.items():
        if not dotted(name) or not isinstance(slot, Slot) or not text(slot.label):
            return f"credential slot {name!r} needs a plain name and a labelled Slot"
    return core_problem(manifest)


def core_problem(manifest: Manifest) -> str:
    """Why a manifest's ``core_credentials`` can't be used, or "". A job
    gets both kinds of slot by name alone, so the names may not clash."""
    names = manifest.core_credentials
    if not isinstance(names, (tuple, list)):
        return "core_credentials must be a tuple of slot names"
    for name in names:
        if not isinstance(name, str) or name not in CORE_SLOTS:
            return f"Sync itself has no credential slot {name!r}"
        if name in manifest.credentials:
            return f"credential slot {name!r} is both its own and Sync's"
    if len(names) != len(set(names)):
        return "core_credentials names the same slot twice"
    return ""


def lookup_problem(manifest: Manifest, tree: schema.Node) -> str:
    """Why the pages couldn't ask a service for what the config can refer
    to (``Manifest.lookups``), or "": a field whose names nobody can look up
    could never be filled in."""
    lookups = manifest.lookups
    if not isinstance(lookups, Mapping):
        return "lookups must map each kind of reference to a credential slot"
    own = {
        kind
        for kind in schema.reference_kinds(tree)
        if not references.KINDS[kind].core_slot
    }
    if missing := sorted(own - set(lookups)):
        return f"lookups must name the credential slot for {', '.join(missing)}"
    for kind, name in lookups.items():
        if kind not in own:
            return (
                f"lookups names {kind!r}, which the config can't hold or which "
                "Sync's own slot reads"
            )
        slot = manifest.credentials.get(name) if isinstance(name, str) else None
        if slot is None:
            return f"lookups names no credential slot of the module for {kind!r}"
        if tuple(slot.kinds) != (references.KINDS[kind].credential,):
            return f"credential slot {name!r} can't be used to look up {kind!r}"
    return ""


def check_datasets(manifests: Iterable[Manifest]) -> None:
    """Refuse modules whose datasets can't be made: one that two modules
    produce, one consumed that none does, or modules each waiting for
    another's (jobs spec, Datasets)."""
    manifests = list(manifests)
    producers: dict[str, str] = {}
    for manifest in manifests:
        for dataset in manifest.produces:
            other = producers.setdefault(dataset, manifest.name)
            if other != manifest.name:
                raise ManifestError(
                    f"Modules {other!r} and {manifest.name!r} both produce "
                    f"the dataset {dataset!r}"
                )
    waits: dict[str, set[str]] = {}
    for manifest in manifests:
        for dataset in manifest.consumes:
            if dataset not in producers:
                raise ManifestError(
                    f"Module {manifest.name!r}: no installed module produces "
                    f"the dataset {dataset!r}, which it consumes"
                )
        waits[manifest.name] = {producers[dataset] for dataset in manifest.consumes}
    try:
        TopologicalSorter(waits).prepare()
    except CycleError as error:
        loop = " -> ".join(error.args[1])
        raise ManifestError(f"Modules wait for each other's datasets: {loop}") from None


def check(manifest: Manifest) -> schema.Node:
    """Refuse a manifest the core cannot run or render; return its schema.

    Raises ``ManifestError`` for a bad name, a missing or extra upgrade, a
    job, dataset name or credential slot that can't be used
    (``declaration_problem``), a config model with an unsupported field
    (``schema.SchemaError``), a reference that can't be looked up
    (``lookup_problem``), a bad ``dropped_collections`` entry, or
    defaults that do not validate or that repeat a record id (every
    module starts from its defaults, so they must be a valid document).
    """
    if not isinstance(manifest, Manifest):
        raise ManifestError(f"{manifest!r} is not a Manifest")
    name = manifest.name

    def refuse(problem: str) -> ManifestError:
        """The error for this module."""
        return ManifestError(f"Module {name!r}: {problem}")

    if not isinstance(name, str) or not NAME.fullmatch(name):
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
    if problem := declaration_problem(manifest):
        raise refuse(problem)
    try:
        tree = schema.read(manifest.config_model)
    except schema.SchemaError as error:
        raise refuse(str(error)) from error
    if problem := lookup_problem(manifest, tree):
        raise refuse(problem)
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
