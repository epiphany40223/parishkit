"""The Runs page: each job's last result and next run, the run under way and
those in line (Sync UI spec, Runs; #2214 task 8).

The page reads itself again (UI-R-012) in four regions, each with a template
of its own. What a person can press stands apart from what changes every 2 s:

* ``runs-jobs``: the jobs, with Run now and Turn back on;
* ``runs-now``: each run that has started, with Cancel run and the links to
  its steps' logs. With none, the last run that ended;
* ``runs-steps``: how far the steps of those runs are;
* ``runs-waiting``: the runs in line, with Cancel run.

Nothing in an answer differs each time: a moment is sent as it is, and the
browser counts from it (``runs.js``).

``runs-log`` is no region: ``runs.js`` asks for what the runs have logged
after the last answer, and adds it to what is there.
"""

import re

from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from parishkit.sync import inplace, maintenance, scheduler
from parishkit.sync.logbook import pages as logs
from parishkit.sync.logbook import query
from parishkit.sync.maintenance import maintenance_exempt
from parishkit.sync.modules.storage import Refused
from parishkit.sync.modules.views import actor

from . import catalog, graph, limits, previews, queue
from .graph import JobKey
from .models import ACTIVE, Kind, Run, State, Step

TEMPLATE = "sync/jobs/runs.html"
REGIONS = {
    "runs-jobs": "sync/jobs/jobs.html",
    "runs-now": "sync/jobs/now.html",
    "runs-steps": "sync/jobs/steps.html",
    "runs-waiting": "sync/jobs/waiting.html",
}
LOG = "runs-log"
PREVIEW = "cf-preview-region"  # on a module's pages (panel.py)
STATE = "sched-state-"  # and a job's name: on its Schedule tab (settings_views.py)
# The most log lines in one answer, and on the page while it follows them.
LOG_LINES = 200
# The most of one message. The Logs page has the whole.
LOG_MESSAGE = 500
NOT_HERE = "Jobs run only in Sync's own container."
STARTED = "It has started meanwhile, so nothing was cancelled yet."
WILL_NOT_START = "Does not start, as this run is being cancelled."
# Each state's word, colour and icon (UI-R-022). Without an icon it is work in
# progress, which has the spinner.
RUNNING = ("Running", "info", "")
CANCEL_REQUESTED = ("Cancel requested", "info", "")
STUCK = ("Can't be stopped", "danger", "lock")
WAITING = ("Waiting", "neutral", "clock")
BADGES = {
    State.QUEUED: WAITING,
    State.RUNNING: RUNNING,
    State.SUCCEEDED: ("Succeeded", "success", "ok"),
    State.FAILED: ("Failed", "danger", "error"),
    State.CANCELLED: ("Cancelled", "neutral", "stop"),
    State.TIMED_OUT: ("Timed out", "danger", "timeout"),
    State.STALLED: ("Stalled", "danger", "pause"),
    State.SKIPPED: ("Skipped", "neutral", "skip"),
    State.INTERRUPTED: ("Interrupted", "warning", "interrupted"),
}
PAUSED = ("Paused", "warning", "warning")
BAD = (State.FAILED, State.TIMED_OUT, State.STALLED)
# What of a refusal is left for the one line under Run now: not the rest.
SHORTER = re.compile(r"(is paused|could not be stopped)\b.*")


@never_cache
@require_safe
def runs_page(request):
    """The Runs page, or what its own reads ask for."""
    if inplace.region(request) == LOG:
        regions = {LOG: "sync/jobs/log_lines.html"}
        context = log_lines(catalog.entries(), request.GET.get("after", ""))
        return inplace.respond(request, TEMPLATE, context, regions=regions)
    return answer(request)


@never_cache
@require_POST
def run_now(request, module, job):
    """Queue a run of one job for a person."""
    key = JobKey(module, job)
    if not scheduler.here():
        return inplace.refuse(request, 409, "not_here", NOT_HERE)
    try:
        run = queue.run_now(key, actor(request), timezone.now())
    except Refused as refused:
        status = 404 if refused.code == "unknown" else 409
        return inplace.refuse(request, status, refused.code, refused.message)
    scheduler.wake()
    return answer(request, f"Run {run.pk} was put in line.", key=key)


@never_cache
@require_POST
def turn_on(request, module, job):
    """Turn a job back on that was paused after three crashes."""
    key = JobKey(module, job)
    entries = catalog.entries()
    if key not in entries:
        return inplace.refuse(request, 404, "unknown", "Sync has no such job.")
    title = entries[key].title
    if not queue.turn_on(key, actor(request)):
        text = f"{title} was turned back on already."
        return answer(request, text, turned_on=key, key=key)
    scheduler.wake()
    return answer(request, f"{title} was turned back on.", turned_on=key, key=key)


@maintenance_exempt
@never_cache
@require_POST
def cancel(request, number):
    """Cancel a run for a person. During an update a run that has started can
    be cancelled too, as the update waits for it.

    The form says whether the run had started when it asked: what Cancel does
    differs then. If it has started since, nothing is cancelled and the person
    is asked again, with the words that are true now."""
    run = get_object_or_404(Run, pk=number)
    if run.started_at is None and maintenance.active():
        return maintenance.refusal(request)
    if not scheduler.here():
        return inplace.refuse(request, 409, "not_here", NOT_HERE)
    unstarted = request.POST.get("started") != "yes"
    if scheduler.cancel(run, actor(request), unstarted=unstarted):
        # One that hadn't started, or has only a stuck step, ends at once.
        text = f"Cancel of run {number} requested."
        if run.ended_at is not None:
            text = f"Run {number} was cancelled."
        return answer(request, text, run=run)
    run.refresh_from_db()
    if run.ended_at is not None:
        return answer(request, f"Run {number} had ended already.", run=run)
    if run.cancel_at is not None:
        text = f"Cancel of run {number} was requested already."
        return answer(request, text, run=run)
    return answer(request, STARTED, run=run, status=409)


def of_preview(run, request) -> bool:
    """Whether a Preview's own panel asked, on its module's pages."""
    return inplace.region(request) == PREVIEW and hasattr(run, "preview_result")


def answer(
    request, status_text=None, *, turned_on=None, run=None, status=200, key=None
):
    """The page, or the one region a request of the page names. A job's own
    button (``key``) can also stand on its module's Schedule tab.

    The control that was used may be gone from it. Then Run now has the focus
    beside the button of a job just ``turned_on``, and a region's heading if
    it has no Cancel for ``run`` any more. Refused with ``status``, the region
    asks about ``run`` again."""
    wanted = inplace.region(request)
    if of_preview(run, request):
        from . import panel

        which = run.preview_result.module, run.preview_result.record
        said = {"status": status, "status_text": status_text}
        return panel.answer(request, *which, run=run, **said)
    if key is not None and wanted == f"{STATE}{key.job}":
        from . import settings_views

        return settings_views.state(request, key, status_text, turned_on == key)
    context = {
        "title": "Runs",
        "current": "runs",
        "updating": maintenance.active(),
        "turned_on": turned_on,
    }
    entries = catalog.entries()
    if wanted not in REGIONS or wanted == "runs-jobs":
        context |= {"jobs": jobs(entries, timezone.now()), "paused": PAUSED}
    if wanted != "runs-jobs":
        context |= runs(entries, context["updating"])
    if wanted not in REGIONS:
        context |= {"log": log_lines(entries), "log_lines": LOG_LINES}
    if run is not None:
        there = context["waiting" if wanted == "runs-waiting" else "started"]
        can = {each["run"].pk for each in there if each["can_cancel"]}
        context["to_heading"] = run.pk not in can
    if status != 200:
        context["ask"] = described(run, entries, context["updating"])
    return inplace.respond(
        request,
        TEMPLATE,
        context,
        regions=REGIONS,
        status=status,
        status_text=status_text,
    )


# ---- The jobs ----------------------------------------------------------------


def jobs(entries, now, only=None) -> list[dict]:
    """Every installed job as its row shows it, in the fixed order, or the
    one job ``only``."""
    zone = queue.parish_zone()
    active = queue.active_steps()
    rows = []
    for key, entry in entries.items():
        if only not in (None, key):
            continue
        of_job = Step.objects.filter(module=key.module, job=key.job, preview=False)
        now_active = active.get(key)
        last = now_active or of_job.order_by("-pk").first()
        before = None
        if now_active is not None and not now_active.stuck:
            before = of_job.filter(ended_at__isnull=False).order_by("-pk").first()
        goes = entry.on and not entry.paused
        lacks = lacking(key, entries) if goes else ""
        timed = goes and not lacks and entry.schedule is not None
        rows.append(
            {
                "key": key,
                "id": f"{key.module}-{key.job}",
                "entry": entry,
                "last": last and shown(last, entries),
                # While it waits or runs: how it went the last time.
                "before": before and shown(before, entries),
                "next": entry.schedule.next_due(now, zone) if timed and zone else None,
                "no_zone": timed and zone is None,
                "lacks": lacks,
                "refusal": why_not(key, entries, now_active),
            }
        )
    return rows


def lacking(key, entries) -> str:
    """Which job that this one needs, if only for another that it needs, is
    off, or nothing. At its time it would be skipped for that. A needed job
    that is paused has an alert of its own."""
    for needed in graph.plan([key]):
        if needed != key and not entries[needed].on:
            return f"{entries[needed].title} is off"
    return ""


def why_not(key, entries, active) -> str:
    """Why Run now is unavailable at a job, or nothing: in fewer words than
    ``queue.refusal`` where the row says the rest."""
    if not entries[key].on:
        return "It is off."
    if active is not None and not active.stuck:
        running = active.state == State.RUNNING
        return "It is running." if running else "It is in line."
    refused = queue.refusal(key, entries)
    return SHORTER.sub(r"\1.", refused.message) if refused else ""


# ---- The runs ----------------------------------------------------------------


def runs(entries, updating) -> dict:
    """The runs that have started and the ones in line. With none under way,
    the last that ended stands in its place, so that its result can be read."""
    every = Run.objects.select_related("preview_result").prefetch_related("steps")
    unended = list(every.filter(ended_at=None).order_by("pk"))
    under_way = [run for run in unended if run.started_at is not None]
    started = under_way or last_run(every)
    return {
        "under_way": bool(under_way),
        "started": [described(run, entries, updating) for run in started],
        "waiting": [
            described(run, entries, updating)
            for run in unended
            if run.started_at is None
        ],
    }


def last_run(every) -> list[Run]:
    """The last run of ``every`` that ended, if one has: what the page shows
    while none is under way."""
    ran = every.filter(ended_at__isnull=False, started_at__isnull=False)
    return list(ran.exclude(kind=Kind.PREVIEW).order_by("-pk")[:1])


def described(run, entries, updating) -> dict:
    """One run with its steps, as the page shows it."""
    failing = scheduler.failing()
    line = queue.line(run, limits.in_force(), failing=failing, updating=updating)
    steps = sorted(run.steps.all(), key=lambda step: step.position)
    cancelling = run.ended_at is None and run.cancel_at is not None
    waits = dict.fromkeys(line.reasons, WILL_NOT_START) if cancelling else line.reasons
    drawn = [shown(step, entries, run, waits.get(step.pk)) for step in steps]
    # Its other steps have ended, and it has no end until Sync is restarted.
    stuck = {step.state for step in steps if not step.stuck}.isdisjoint(ACTIVE)
    if run.ended_at is not None:
        badge = BADGES[run.outcome]
    elif stuck:
        badge = STUCK
    elif cancelling:
        badge = CANCEL_REQUESTED
    else:
        badge = RUNNING if run.started_at else WAITING
    return {
        "run": run,
        "title": ", ".join(
            each["title"] for step, each in zip(steps, drawn, strict=True) if step.asked
        ),
        "badge": badge,
        "cancelling": cancelling,
        "can_cancel": run.ended_at is None and not stuck,
        "steps": drawn,
        "logs": [each for each in drawn if each["step"].started_at],
        "place": line.place,
        # Nothing of a run in line starts before its first step does.
        "reason": next(iter(line.reasons.values()), ""),
    }


def shown(step, entries, run=None, waits=None) -> dict:
    """One step as the page shows it. ``waits`` is why it does, if so."""
    run = run or step.run
    running = step.state == State.RUNNING and not step.stuck
    if step.stuck:
        badge = STUCK
    elif running and run.cancel_at is not None:
        badge = CANCEL_REQUESTED
    else:
        badge = BADGES[step.state]
    live = scheduler.live(step.pk) if running else None
    old = previews.too_old(run, timezone.now())
    return {
        "step": step,
        "title": queue.title(queue.key_of(step), entries),
        "badge": badge,
        "running": running,
        "bad": step.stuck or step.state in BAD,
        # Where its reason stands whole: one that didn't start has no log, but
        # for a skip's reason.
        "see_log": step.stuck
        or step.state == State.SKIPPED
        or bool(step.started_at and step.ended_at and step.state != State.SUCCEEDED),
        "took": took(step),
        # A reason is there only once it has ended badly; a summary if well.
        "words": waits or ("" if old else step.reason or step.summary),
        "progress": progress(step.progress) if running else None,
        "changes": changes(step.counts),
        "memory": megabytes(live.memory if live else step.peak_memory),
        "cpu": f"{live.cpu:.0%}" if live and live.cpu is not None else "",
    }


def log_lines(entries, after=None) -> dict:
    """What the runs have logged after the id ``after``, as a read has it.
    For the page itself (``None``), since the runs that it shows started."""
    every = Run.objects.all()
    under_way = list(every.filter(ended_at=None, started_at__isnull=False))
    started = under_way or last_run(every)
    since, runs = None, ()
    if after is None:
        since = min((run.started_at for run in started), default=None)
        now = timezone.now()
        if any(run.started_at > (run.ended_at or now) for run in started):
            # The server's clock was put back: that time finds nothing.
            runs = [run.pk for run in started]
    else:
        known = after.isascii() and after.isdigit() and len(after) < 19
        after = int(after) if known else None
    rows, newest = query.of_runs(after, since, LOG_LINES, runs)
    lines = []
    for row in rows:
        word, icon = logs.level_words(row.level)
        lines.append(
            {
                "at": row.at,
                "title": queue.title(JobKey(row.module, row.job), entries),
                "level": word,
                "icon": icon,
                "message": row.message[:LOG_MESSAGE],
                "cut": len(row.message) > LOG_MESSAGE,
            }
        )
    # With several runs under way, the whole log of the last 24 hours.
    whole = reverse("sync:logs")
    if len(started) == 1:
        whole += f"?run={started[0].pk}&range=all"
    return {
        "lines": lines,
        "newest": newest,
        "whole": whole,
        "busy": bool(under_way),
    }


def took(step) -> str:
    """How long a step took, once it has ended, such as "1 min 17 s"."""
    if not (step.started_at and step.ended_at):
        return ""
    total = max(0, int((step.ended_at - step.started_at).total_seconds()))
    minutes, seconds = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def progress(saved: dict) -> dict | None:
    """How far a step's phase is: its words, its count and its bar's values.
    There is no bar when the job doesn't know the total."""
    if not saved:
        return None
    done, total, unit = saved["done"], saved["total"], saved["unit"]
    count = f"{done:,} of {total:,} {unit}" if total else f"{done:,} {unit}"
    return {
        "phase": saved["message"] or saved["phase"],
        "count": count.strip() if total or done else "",
        "total": total,
        # The job's total can be a guess, which it then passes.
        "done": min(done, total) if total else done,
    }


def changes(counts: dict) -> str:
    """What a step changed, such as "14 added, 3 removed"."""
    words = [
        f"{counts[name]:,} {name}"
        for name in ("added", "removed", "updated")
        if counts.get(name)
    ]
    if number := counts.get("errors"):
        words.append("1 error" if number == 1 else f"{number:,} errors")
    return ", ".join(words) or ("No changes" if counts else "")


def megabytes(number: int | None) -> str:
    """An amount of memory, as the page shows it."""
    return "" if number is None else f"{number / 2**20:,.0f} MB"
