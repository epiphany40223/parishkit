"""The runs that have ended: the Past runs page, and each run's own (Sync UI
spec, Runs; #2214 task 10).

Both only read. The list is paged by run number, which never goes back, and
so asks as little of a year of runs as of a day's. A run that hasn't ended is
on the Runs page alone, where it can be cancelled.
"""

from urllib.parse import urlencode

from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import inplace, maintenance

from . import catalog, previews, queue, views
from .alerts import both
from .graph import JobKey
from .models import Kind, Run, State, Step

REGION = "history"
PAGE = 50
# What the Result filter offers: its value, its words and the outcomes.
RESULTS = (
    ("", "All results", ()),
    ("well", "Succeeded", (State.SUCCEEDED,)),
    (
        "badly",
        "Went badly",
        (State.FAILED, State.TIMED_OUT, State.STALLED, State.INTERRUPTED),
    ),
    ("skipped", "Skipped", (State.SKIPPED,)),
    ("cancelled", "Cancelled", (State.CANCELLED,)),
)


@never_cache
@require_safe
def past_runs(request):
    """The runs that have ended, newest first, or those that match the
    filters. Values that make no sense are passed over."""
    entries = catalog.entries()
    jobs = [(f"{key.module}.{key.job}", entry.title) for key, entry in entries.items()]
    job, result = request.GET.get("job", ""), request.GET.get("result", "")
    job = job if job in dict(jobs) else ""
    outcomes = {value: found for value, _, found in RESULTS}
    result = result if result in outcomes else ""
    every = Run.objects.filter(ended_at__isnull=False)
    found = every
    key = JobKey(*job.split(".", 1)) if job else None
    if key:
        # Its own result: a run that failed may have done this job well.
        steps = Step.objects.filter(run=OuterRef("pk"), module=key.module, job=key.job)
        if result:
            steps = steps.filter(state__in=outcomes[result])
        found = found.filter(Exists(steps))
    elif result:
        found = found.filter(outcome__in=outcomes[result])
    rows, newer, older = page(found, request.GET)
    filters = {
        name: value for name, value in (("job", job), ("result", result)) if value
    }
    # Where the page stands, which a run that ends meanwhile doesn't move.
    where = {"before": newer + 1} if newer else {}
    return inplace.respond(
        request,
        "sync/jobs/past.html",
        {
            "title": "Past runs",
            "current": "runs",
            "jobs": [("", "All jobs"), *jobs],
            "results": [(value, words) for value, words, _ in RESULTS],
            "job": job,
            "result": result,
            "rows": [summary(run, entries, key) for run in rows],
            "filters": filters.items(),
            "newer": newer,
            "older": older,
            "address": urlencode(filters | where),
            "none": not rows and not every.exists(),
        },
        regions={REGION: "sync/jobs/past_runs.html"},
    )


def page(found, asked) -> tuple[list[Run], int | None, int | None]:
    """One page of ``found``, newest first: those ``before`` a run's number,
    or else the ones just ``after`` it. With it, the number to ask for newer
    ones after, and for older ones before, if there are any."""
    before, after = number(asked.get("before")), number(asked.get("after"))
    found = found.select_related("preview_result").prefetch_related("steps")
    rows = []
    if before is not None:
        rows = list(found.filter(pk__lt=before).order_by("-pk")[:PAGE])
    elif after is not None:
        rows = list(found.filter(pk__gt=after).order_by("pk")[:PAGE])[::-1]
    if len(rows) < PAGE and (before is None or not rows):
        # The first page, also where fewer are newer than a page holds.
        rows = list(found.order_by("-pk")[:PAGE])
    if not rows:
        return [], None, None
    first, last = rows[0].pk, rows[-1].pk
    newer = first if found.filter(pk__gt=first).exists() else None
    return rows, newer, last if found.filter(pk__lt=last).exists() else None


def number(text: str | None) -> int | None:
    """A run's number in an address, or None if it isn't one."""
    known = text and text.isascii() and text.isdigit() and len(text) < 19
    return int(text) if known else None


def summary(run, entries, key=None) -> dict:
    """A run that has ended, as one row shows it. Its steps were fetched. Its
    result and its figures are those of the job ``key``, if the list is of that
    job's runs."""
    steps = sorted(run.steps.all(), key=lambda step: step.position)
    own = next((step for step in steps if queue.key_of(step) == key), None)
    result = own.state if own else run.outcome
    counts: dict[str, int] = {}
    counted = [own] if own else steps
    for step in counted:
        for name, count in step.counts.items():
            counts[name] = counts.get(name, 0) + count
    asked = [queue.title(queue.key_of(step), entries) for step in steps if step.asked]
    differs = own and own.state != run.outcome
    words = own.reason if own else reason(run, steps, entries)
    if previews.too_old(run, timezone.now()):
        words = ""
    return {
        "run": run,
        "title": ", ".join(asked),
        "badge": views.BADGES[result],
        "bad": result in views.BAD,
        "words": words,
        "whole": views.BADGES[run.outcome][0].lower() if differs else "",
        "took": views.took(own or run),
        "changes": views.changes(counts),
        "memory": views.megabytes(
            max(filter(None, (step.peak_memory for step in counted)), default=None)
        ),
    }


def reason(run, steps, entries) -> str:
    """What a row says under a run's result: the first thing that went wrong,
    as the run's own page has each step's. In a run that succeeded, which of
    the jobs asked for were skipped all the same."""
    if run.outcome != State.SUCCEEDED:
        bad = next((step for step in steps if step.state in views.BAD), None)
        bad = bad or next((step for step in steps if step.reason), None)
        return bad.reason if bad else ""
    left = [step for step in steps if step.asked and step.state == State.SKIPPED]
    if not left:
        return ""
    names = [queue.title(queue.key_of(step), entries) for step in left]
    words = f"{both(names)} {'was' if len(left) == 1 else 'were'} skipped"
    reasons = {step.reason for step in left}
    return f"{words}: {reasons.pop()}" if len(reasons) == 1 else f"{words}."


@never_cache
@require_safe
def one_run(request, number):
    """One run that has ended: what each of its steps did."""
    run = get_object_or_404(Run.objects.prefetch_related("steps"), pk=number)
    if run.ended_at is None:
        return redirect("sync:runs")
    each = views.described(run, catalog.entries(), maintenance.active())
    context = {
        "title": f"Run {run.pk}",
        "current": "runs",
        "each": each,
        "started": [each],
        "took": views.took(run),
    }
    return inplace.respond(request, "sync/jobs/run.html", context, regions={})


def latest(entries, most: int = 5) -> list[dict]:
    """The last runs that ended, for the Dashboard. Not Previews, which say
    nothing of how the jobs do."""
    ended = Run.objects.filter(ended_at__isnull=False).exclude(kind=Kind.PREVIEW)
    ended = ended.prefetch_related("steps").order_by("-pk")
    return [summary(run, entries) for run in ended[:most]]
