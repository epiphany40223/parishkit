"""Previews: asking for one, and what it would do (jobs spec, Preview runs).

A Preview is a run of a module's first job against edits that aren't saved.
The queue runs it as any run. What is its own is here: its document, which goes
with the end of the run, and its result, a list that names people.

**No result is shown or kept for longer than a day.** ``shown`` asks for the
time itself, so that it doesn't rely on ``forget_old``, which deletes: a
database that was restored from a backup can hold old ones.
"""

from datetime import datetime

from django.db import transaction
from django.db.models import Q

from parishkit.sync import audit
from parishkit.sync.modules import registry, storage
from parishkit.sync.modules.storage import Draft, Refused
from parishkit.sync.secrets import slots

from . import PREVIEW_RESULTS_KEPT, graph, queue
from .graph import JobKey
from .models import ACTIVE, Kind, PreviewDocument, PreviewResult, Run, Step
from .protocol import Change

# The states of a slot whose credential a job is given (``slots.status``).
USABLE = (slots.VALID, slots.EXPIRING_SOON, slots.REFRESH_FAILED)


def ask(draft: Draft, actor: str, now: datetime) -> Run:
    """Queue a Preview for a person, and let go of the last one of the same
    record. Refused, in words for them, when it can't run."""
    with transaction.atomic():
        if refused := refusal(draft.name, actor):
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


def refusal(module: str, actor: str = "") -> Refused | None:
    """Why no Preview of this module can be asked for now, if so. The edits
    themselves are ``storage.draft``'s to refuse, and an update is too."""
    if run := under_way(module):
        whose = "Your" if run.actor == actor else f"{run.actor}'s"
        return Refused(
            "blocked",
            f"{whose} Preview of this module is still under way (run {run.pk}). Wait "
            "for it, or cancel it.",
        )
    for key in graph.plan([first_job(module)]):
        if missing := missing_credential(key.module):
            return Refused("credential", missing)
    return None


def missing_credential(module: str) -> str:
    """Which credential a module's job can't do without and doesn't have, or
    nothing. Whether the service takes it is seen as the job runs."""
    manifest = registry.get(module)
    needed = [(slots.CORE, name) for name in manifest.core_credentials]
    needed += [
        (module, name) for name, slot in manifest.credentials.items() if slot.required
    ]
    for owner, name in needed:
        if slots.status(owner, name).state not in USABLE:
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
    that records its end. Nothing if another Preview has taken its place."""
    found = PreviewResult.objects.filter(run=step.run_id, module=step.module)
    found.update(
        changes=[[each.what, each.whom, each.why] for each in changes],
        dropped=dropped,
    )


def is_recent(now: datetime) -> Q:
    """The results that may be shown: those of a run that hasn't ended, or did
    within the last day. An end that is well ahead of now was written by a
    clock that has been put back since."""
    return Q(run__ended_at=None) | Q(
        run__ended_at__gt=now - PREVIEW_RESULTS_KEPT,
        run__ended_at__lte=now + queue.CLOCK_SLACK,
    )


def shown(module: str, record: str, now: datetime) -> PreviewResult | None:
    """The last Preview of a record, or of the module's own settings, if it may
    be shown still."""
    found = PreviewResult.objects.filter(is_recent(now), module=module, record=record)
    return found.select_related("run").first()


def forget_old(now: datetime) -> int:
    """Delete the results that are too old, and say how many. It looks first,
    as the scheduler asks in each pass and a transaction takes the lock."""
    old = ~is_recent(now)
    return forget(old) if PreviewResult.objects.filter(old).exists() else 0


def forget(which: Q) -> int:
    """Delete these results, and what their runs' steps said in words, in case
    a module put a name there after all. The runs stay in the history."""
    with transaction.atomic():
        runs = list(PreviewResult.objects.filter(which).values_list("run", flat=True))
        if runs:
            PreviewResult.objects.filter(run__in=runs).delete()
            ended = Step.objects.filter(run__in=runs).exclude(state__in=ACTIVE)
            ended.update(progress={}, reason="", summary="")
    return len(runs)


def current_mark(module: str, record: str) -> str:
    """The mark of what is saved now, to compare a result's with."""
    return storage.fingerprint(module, storage.newest(module).document, record)
