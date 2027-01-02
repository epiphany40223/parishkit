"""What the jobs of a run want from the module that makes their data (jobs
spec, Module API): ``ctx.wanted``.

Much of what a service has is used by no setting, such as most of ParishSoft's
ministries. So a job that makes data for others asks here which entities their
settings refer to, and loads only those.

It goes by the settings that are saved when it is asked. A reader takes its own
when its step starts, which may be newer. So ``settings`` says which ones were
looked at: only a reader whose own are newer may meet an entity that wasn't
loaded.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from parishkit.sync.modules import registry, schema, storage
from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.modules.references import Use

from .models import PreviewDocument, Step


@dataclass(frozen=True)
class Wanted:
    """``uses``: every entity that the readers' settings refer to, also in a
    record that is turned off, as a Preview may be of that one. ``settings``:
    for each reader, the number of the settings that were looked at, or None
    for the edits that a Preview tries."""

    uses: frozenset[Use]
    settings: Mapping[str, int | None]

    def of(self, kind: str) -> frozenset[int | str]:
        """The IDs of one kind, such as ``ps_ministry``."""
        return frozenset(use.id for use in self.uses if use.kind == kind)


def wanted(run: int, producer: Manifest) -> Wanted:
    """What the readers of ``producer``'s data want in this run. They are the
    modules that have a job in it. A run without any was asked for by Run now
    on the producer itself, and then they are all that are on."""
    readers = [
        manifest.name
        for manifest in registry.all()
        if set(manifest.consumes) & set(producer.produces)
    ]
    if not readers:
        return Wanted(frozenset(), {})
    here = Step.objects.filter(run=run, module__in=readers)
    asked = set(here.values_list("module", flat=True))
    if not asked:
        on = ModuleState.objects.filter(module__in=readers, enabled=True)
        asked = set(on.values_list("module", flat=True))
    edits = PreviewDocument.objects.filter(run=run).first()
    uses: set[Use] = set()
    settings: dict[str, int | None] = {}
    for name in readers:
        if name not in asked:
            continue
        if edits is not None and edits.module == name:
            number, document = None, edits.document
        else:
            revision = storage.newest(name)
            number, document = revision.number, revision.document
        settings[name] = number
        uses.update(schema.references_in(document, registry.tree(name)))
    return Wanted(frozenset(uses), settings)
