"""Previews: asking for one, and what it would do (jobs spec, Preview runs).

A Preview is a run of a module's first job against edits that aren't saved.
The queue runs it as any run. What is its own is here: its document, which goes
with the end of the run, and its result, a list that names people.

**No result, and no word of a Preview's job, is shown or kept for longer than
a day.** What shows them asks for the time itself (``too_old``), so that it
doesn't rely on ``forget_old``, which deletes: a database that was restored
from a backup can hold old ones.
"""

import json
from datetime import datetime

from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from parishkit.sync import audit
from parishkit.sync.modules import registry, storage
from parishkit.sync.modules.storage import Draft, Refused
from parishkit.sync.secrets import slots

from . import PREVIEW_DOCUMENT_BYTES, PREVIEW_RESULTS_KEPT, catalog, graph, queue
from .graph import JobKey
from .models import ACTIVE, Kind, PreviewDocument, PreviewResult, Run, Step
from .protocol import Change

# The states of a slot whose credential a job is given (``slots.status``).
USABLE = (slots.VALID, slots.EXPIRING_SOON, slots.REFRESH_FAILED)
TOO_LARGE = "This module's settings are too large for a Preview."


def ask(draft: Draft, actor: str, now: datetime) -> Run:
    """Queue a Preview for a person, and let go of the last one of the same
    record. Refused, in words for them, when it can't run."""
    if len(json.dumps(draft.document).encode()) > PREVIEW_DOCUMENT_BYTES:
        raise Refused("too_large", TOO_LARGE)
    with transaction.atomic():
        if refused := refusal(draft.name, draft.record, actor):
            raise refused
        key = first_job(draft.name)
        run = queue.add(Kind.PREVIEW, [key], graph.plan([key]), now, actor=actor)
        PreviewDocument.objects.create(
            run=run,
            module=draft.name,
            record=draft.record,
            document=draft.document,
            config_version=registry.get(draft.name).config_version,
        )
        forget(Q(module=draft.name, record=draft.record))
        PreviewResult.objects.create(
            run=run,
            module=draft.name,
            record=draft.record,
            number=draft.number,
            mark=draft.mark,
        )
        # Which record, and nothing of what is in it.
        audit.record(
            "module.preview",
            actor=actor,
            target=draft.name,
            module=draft.name,
            details={"run": run.pk, "record": draft.record or None},
        )
    return run


def first_job(module: str) -> JobKey:
    """The job that a Preview of this module runs."""
    return JobKey(module, registry.get(module).jobs[0].name)


def refusal(module: str, record: str = "", actor: str = "") -> Refused | None:
    """Why no Preview of this module can be asked for now, if so. The edits
    themselves are ``storage.draft``'s to refuse, and an update is too."""
    if words := busy(under_way(module), record, actor):
        return Refused("blocked", words)
    if words := stuck(module):
        return Refused("blocked", words)
    if words := lacking(module, can_be_used):
        return Refused("credential", words)
    return None


def stuck(module: str) -> str:
    """Which job that could not be stopped a Preview of this module would be
    skipped for, or nothing: as for Run now, a person is told at once."""
    running = queue.running_steps()
    for key in graph.plan([first_job(module)]):
        if step := queue.stuck_in(key.module, running):
            return queue.still_active(
                queue.title(queue.key_of(step), catalog.entries()), step
            )
    return ""


def busy(run: Run | None, record: str, actor: str) -> str:
    """Whose Preview of a module is under way (``run``), or nothing, and where
    it can be cancelled, as a page of ``record`` or of the module says it."""
    if run is None:
        return ""
    whose = "Your" if run.actor == actor else f"{run.actor}'s"
    where = " on the Runs page" if is_elsewhere(run, record) else ""
    return (
        f"{whose} Preview of this module is under way (run {run.pk}). Wait "
        f"for it, or cancel it{where}."
    )


def is_elsewhere(run: Run | None, record: str) -> bool:
    """Whether the Preview under way is of something else than this page's
    ``record``, whose panel then doesn't show it."""
    return run is not None and run.preview_result.record != record


def can_be_used(owner: str, name: str) -> bool:
    """Whether a job would be given this slot's credential. It opens it."""
    return slots.status(owner, name).state in USABLE


def lacking(module: str, there=slots.filled) -> str:
    """Which credential a Preview of this module lacks, or nothing. A page asks
    only whether one is chosen, as to open it is for the press."""
    for key in graph.plan([first_job(module)]):
        if missing := missing_credential(key.module, there):
            return missing
    return ""


def missing_credential(module: str, there=can_be_used) -> str:
    """Which credential a module's job can't do without and isn't ``there``, or
    nothing. Whether the service takes it is seen as the job runs."""
    manifest = registry.get(module)
    needed = [(slots.CORE, name) for name in manifest.core_credentials]
    needed += [
        (module, name) for name, slot in manifest.credentials.items() if slot.required
    ]
    for owner, name in needed:
        if not there(owner, name):
            return (
                f"{manifest.title} has no credential that it can use for "
                f"{slots.declared(owner, name).label}. Choose one on the Credentials "
                "page."
            )
    return ""


def under_way(module: str) -> Run | None:
    """The Preview of this module that waits or runs, if there is one. One that
    couldn't be stopped holds up no other."""
    steps = Step.objects.filter(state__in=ACTIVE, stuck=False, run__kind=Kind.PREVIEW)
    steps = steps.filter(run__preview_result__module=module).select_related("run")
    step = steps.order_by("pk").first()
    return step.run if step else None


def keep(step: Step, changes: tuple[Change, ...], dropped: int) -> None:
    """Keep what a Preview's own job said that it would do, in the transaction
    that records its end, and not what a job said that makes its data. Nothing
    if another Preview has taken its place."""
    if not step.asked:
        return
    PreviewResult.objects.filter(run=step.run_id).update(
        changes=[[each.what, each.whom, each.why] for each in changes],
        dropped=dropped,
    )


def too_old(run: Run, now: datetime) -> bool:
    """Whether what a Preview's job said may not be shown any more: its run
    ended more than a day ago, or had a step then that couldn't be stopped, as
    such a run ends only with the next restart. An end that is well ahead of
    now was written by a clock that has been put back since. A run without its
    result has nothing to show. Never for another kind of run."""
    if run.kind != Kind.PREVIEW:
        return False
    result = getattr(run, "preview_result", None)
    if result is None:
        return True
    end = result.stuck_at or run.ended_at
    first, last = now - PREVIEW_RESULTS_KEPT, now + queue.CLOCK_SLACK
    return end is not None and not first < end <= last


def are_old(now: datetime) -> Q:
    """The results that ``too_old`` says it of, for the database."""
    first, last = now - PREVIEW_RESULTS_KEPT, now + queue.CLOCK_SLACK
    stuck = Q(stuck_at__lte=first) | Q(stuck_at__gt=last)
    ended = Q(run__ended_at__lte=first) | Q(run__ended_at__gt=last)
    return stuck | (Q(stuck_at=None) & ended)


def shown(module: str, record: str, now: datetime) -> PreviewResult | None:
    """The last Preview of a record, or of the module's own settings, if it may
    be shown still."""
    found = PreviewResult.objects.filter(module=module, record=record)
    result = found.select_related("run").first()
    return None if result is None or too_old(result.run, now) else result


def forget_old(now: datetime) -> int:
    """Delete the results that are too old, and say how many. It looks first,
    as the scheduler asks in each pass and a transaction takes the lock. One
    whose run has a step that still goes on waits for that, which may yet say
    something, and then nothing would find it."""
    going = Step.objects.filter(run=OuterRef("run"), state__in=ACTIVE, stuck=False)
    old = are_old(now) & ~Q(Exists(going))
    return forget(old) if PreviewResult.objects.filter(old).exists() else 0


def forget(which: Q) -> int:
    """Delete these results, and what their runs' steps said in words, in case
    a module put a name there after all; also those of a step that couldn't be
    stopped, which counts as running. Its run hasn't ended, so the edits that
    it tried are still there, and go too. The runs stay in the history."""
    with transaction.atomic():
        runs = list(PreviewResult.objects.filter(which).values_list("run", flat=True))
        if runs:
            PreviewResult.objects.filter(run__in=runs).delete()
            PreviewDocument.objects.filter(run__in=runs).delete()
            over = Step.objects.exclude(state__in=ACTIVE, stuck=False)
            over.filter(run__in=runs).update(progress={}, reason="", summary="")
    return len(runs)


def current_mark(module: str, record: str) -> str:
    """The mark of what is saved now, to compare a result's with."""
    return storage.saved_mark(module, record)
