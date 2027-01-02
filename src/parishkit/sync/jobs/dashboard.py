"""The Dashboard: what needs attention, how each module is, what runs now and
what ran last (Sync UI spec, Dashboard; #2214 task 10).

It only shows. What a person can do about it is on the page that each part
links to, so nothing here has to be pressed, asked about or made unavailable.
Each part is a self-updating region (UI-R-012), and a read makes only its own.
"""

from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import inplace, maintenance
from parishkit.sync.modules import registry
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.version import VERSION

from . import alerts, catalog, history, views
from .models import State

TEMPLATE = "sync/jobs/dashboard.html"
REGIONS = {
    "dash-alerts": "sync/jobs/dash_alerts.html",
    "dash-modules": "sync/jobs/dash_modules.html",
    "dash-running": "sync/jobs/dash_running.html",
    "dash-recent": "sync/jobs/dash_recent.html",
}
ON = ("On", "success", "ok")
OFF = ("Off", "neutral", "off")
BROKEN = ("Broken", "danger", "link-broken")
# Of several jobs' last results, the first of these is a module's. Unlike in
# one run, a job that was skipped is news beside one that went well.
WORST_FIRST = (
    State.FAILED,
    State.TIMED_OUT,
    State.STALLED,
    State.INTERRUPTED,
    State.SKIPPED,
    State.CANCELLED,
    State.SUCCEEDED,
)


@never_cache
@require_safe
def dashboard(request):
    """The Dashboard, or the region that a read of it asks for."""
    wanted = inplace.region(request)
    entries = catalog.entries()
    makes = {
        "dash-alerts": lambda: {"alerts": alerts.standing(entries)},
        "dash-modules": lambda: {"modules": modules(entries)},
        "dash-running": lambda: running(entries),
        "dash-recent": lambda: {"rows": history.latest(entries)},
    }
    context = {"title": "Dashboard", "current": "dashboard", "version": VERSION}
    for region, make in makes.items():
        if wanted not in REGIONS or wanted == region:
            context |= make()
    return inplace.respond(request, TEMPLATE, context, regions=REGIONS)


def running(entries) -> dict:
    """Each step that runs, or, between two steps of a run, the one that it
    goes on with, and how many runs are in line."""
    runs = views.runs(entries, maintenance.active())
    found = []
    for each in runs["started"] if runs["under_way"] else ():
        steps = each["steps"]
        found += [one for one in steps if one["step"].state == State.RUNNING]
        if not any(one["running"] for one in steps):
            found += [one for one in steps if one["step"].state == State.QUEUED][:1]
    return {"running": found, "waiting": len(runs["waiting"])}


def last_result(jobs) -> dict | None:
    """How a module did the last time: the worst that the last run of any of
    its jobs came to. A job that waits or runs is judged by its run before. If
    none has ended yet, the one that waits or runs."""

    def rank(each) -> tuple[int, int]:
        """The worst first, and of those the latest."""
        step = each["step"]
        if step.stuck:
            return -1, -step.pk
        ended = step.state in WORST_FIRST
        place = WORST_FIRST.index(step.state) if ended else len(WORST_FIRST)
        return place, -step.pk

    lasts = [job["before"] or job["last"] for job in jobs if job["last"]]
    return min(lasts, key=rank, default=None)


def when(jobs, on: bool) -> str:
    """When the next run is of a module whose jobs, if ``on``, have no time."""
    jobs = [job for job in jobs if job["entry"].on] if on else []
    if any(job["no_zone"] for job in jobs):
        return "Time zone not chosen"
    if any(not job["entry"].schedule and not job["entry"].paused for job in jobs):
        # It makes data for others.
        return "When its data is needed"
    return "Once it is turned back on" if jobs else "Not scheduled"


def modules(entries) -> list[dict]:
    """Each installed module, with the last run and the next of its jobs."""
    jobs = views.jobs(entries, timezone.now())
    states = {state.module: state for state in ModuleState.objects.all()}
    rows = []
    for manifest in registry.all():
        state = states.get(manifest.name)
        own = [job for job in jobs if job["key"].module == manifest.name]
        on = bool(state and state.enabled)
        badge = ON if on else OFF
        if state and state.upgrade_error:
            badge = BROKEN
        rows.append(
            {
                "title": manifest.title,
                "url": reverse("sync:module", args=[manifest.name]),
                "name": manifest.name,
                "badge": badge,
                "on": on,
                "paused": any(job["entry"].paused for job in own) and views.PAUSED,
                # A job that was turned off doesn't count beside one that is on.
                "last": last_result([job for job in own if job["entry"].on] or own),
                "next": min((job["next"] for job in own if job["next"]), default=None),
                "lacks": next((job["lacks"] for job in own if job["lacks"]), ""),
                "when": when(own, on),
            }
        )
    return rows
