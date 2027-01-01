"""Which jobs a run needs, and in what order (jobs spec, Datasets).

A module that consumes a dataset needs, before each of its jobs, the one job
of the module that produces it. Registration has checked that there is
exactly one and that no modules wait for each other
(``manifest.check_datasets``), so the walks here end.

The order is fixed: a producer before its consumers, and otherwise the order
of ``SYNC_MODULES`` and of each manifest's jobs. Jobs due at the same time
therefore always run in the same order.
"""

from collections.abc import Collection
from typing import NamedTuple

from parishkit.sync.modules import registry


class JobKey(NamedTuple):
    """A job's name: its module's and its own."""

    module: str
    job: str


def every_job() -> list[JobKey]:
    """Every installed job, in the fixed order."""
    return [JobKey(m.name, job.name) for m in registry.all() for job in m.jobs]


def producers(key: JobKey) -> list[JobKey]:
    """The jobs that make the data ``key`` reads, each once."""
    consumed = registry.get(key.module).consumes
    return [
        JobKey(manifest.name, manifest.jobs[0].name)
        for manifest in registry.all()
        if set(manifest.produces) & set(consumed)
    ]


def plan(asked: Collection[JobKey]) -> list[JobKey]:
    """The ``asked`` jobs and every producer they need, each once, in the
    order to run them."""
    order: list[JobKey] = []

    def add(key: JobKey) -> None:
        """Add a job after its producers."""
        if key not in order:
            for producer in producers(key):
                add(producer)
            order.append(key)

    for key in every_job():
        if key in asked:
            add(key)
    return order
