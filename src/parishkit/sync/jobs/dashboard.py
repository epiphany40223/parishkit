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


@never_cache
@require_safe
def dashboard(request):
    """The Dashboard, or the region that a read of it asks for."""
    wanted = inplace.region(request)
    entries = catalog.entries()
    makes = {
        "dash-alerts": lambda: {"alerts": alerts.standing(entries)},
        "dash-modules": lambda: {"modules": modules(entries)},
        "dash-running": lambda: views.runs(entries, maintenance.active()),
        "dash-recent": lambda: {"rows": history.latest(entries)},
    }
    context = {"title": "Dashboard", "current": "dashboard", "version": VERSION}
    for region, make in makes.items():
        if wanted not in REGIONS or wanted == region:
            context |= make()
    return inplace.respond(request, TEMPLATE, context, regions=REGIONS)


def modules(entries) -> list[dict]:
    """Each installed module, with the last run and the next of its jobs."""
    jobs = views.jobs(entries, timezone.now())
    states = {state.module: state for state in ModuleState.objects.all()}
    rows = []
    for manifest in registry.all():
        state = states.get(manifest.name)
        own = [job for job in jobs if job["key"].module == manifest.name]
        lasts = [job["last"] for job in own if job["last"]]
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
                "last": max(lasts, key=lambda each: each["step"].pk, default=None),
                "next": min((job["next"] for job in own if job["next"]), default=None),
                # It makes data for others, and has no time of its own.
                "needed": any(
                    job["entry"].on and not job["entry"].schedule for job in own
                ),
            }
        )
    return rows
