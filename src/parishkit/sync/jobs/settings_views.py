"""The Schedule tab of a module's page (Sync UI spec, "Configuration form"; #2214
task 11): one part for each of its jobs, with three regions.

* ``sched-<job>``: the job's whole part, which its Save answers with. So a save
  never touches what is typed for another job.
* ``sched-state-<job>``: when it runs next, how it went the last time and Run
  now, which reads itself again (UI-R-012).
* ``sched-means-<job>``: what the choices in the form mean, and when the job
  would run if they were saved. schedule.js asks for it after each edit, so that
  only the server ever works out a time.

Times are on the parish's clock here, as the form's are, and the page says so.
"""

from urllib.parse import urlencode

from django.http import Http404, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from parishkit.sync import inplace, maintenance, scheduler
from parishkit.sync.core import changes
from parishkit.sync.modules import registry
from parishkit.sync.modules.storage import Refused
from parishkit.sync.modules.views import actor

from . import catalog, queue, schedule, settings, views
from .graph import JobKey

JOB = "sync/jobs/job_settings.html"
STATE = "sync/jobs/job_state.html"
MEANS = "sync/jobs/job_means.html"
DAYS = tuple(
    (name, words.removesuffix("s"))
    for name, words in zip(schedule.DAYS, schedule.DAY_NAMES, strict=True)
)
# A form's fields that say when the job runs: what its meaning is made from.
WHEN = ("on", "kind", *settings.FRESH)
ERRORS = {
    "on": "This job is",
    "kind": "When it runs",
    "minutes": "Minutes",
    "hours": "Hours",
    "daily_at": "Time",
    "day": "Day",
    "weekly_at": "Time",
    "timeout": "Longest time",
    "stall_timeout": "Time without progress",
}
# A daily or weekly job can miss its time by a lot, so a person may wonder.
MISSED = (
    "If Sync is down at that time, the job runs once Sync is back, unless its next "
    "run is less than 2 hours away."
)


AT_NEED = "If you save this, it runs when another job needs its data."
# The longest that a coming time can be, in words.
LONGEST = "Wednesday, September 30, at 12:30 PM"


def of_module(name: str, now) -> list[dict]:
    """Every job of a module, as its part of the tab shows it."""
    return [described(JobKey(name, job.name), now) for job in registry.get(name).jobs]


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def job_settings(request, module, job):
    """Save a job's settings, or answer one of its regions."""
    key = JobKey(module, job)
    declared = catalog.declared(module, job)
    if declared is None:
        raise Http404
    wanted = inplace.region(request)
    page = f"{reverse('sync:module', args=[module])}?{urlencode({'tab': 'schedule'})}"
    if request.method != "POST":
        if wanted == f"{views.STATE}{job}":
            return state(request, key)
        if wanted == f"sched-means-{job}":
            found = {"means": means(key, request.GET, timezone.now())}
            return inplace.respond(request, MEANS, found, regions={wanted: MEANS})
        return HttpResponseRedirect(page)
    before = settings.saved(key)
    values, errors = settings.read(request.POST, declared, before)
    status, words, stale = 200, "", False
    if errors:
        status, words = 400, "Nothing was saved. Fix what is marked."
    else:
        shown = request.POST.get("version", "")
        try:
            changed = settings.save(key, values, shown, actor(request))
        except settings.OutOfDate as error:
            status, words, stale = 409, error.message, True
        except Refused as error:
            return inplace.refuse(request, 409, error.code, error.message)
        else:
            scheduler.wake()
            words = "Saved." if changed else "Nothing changed: this was saved already."
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(page, status=303)
    refused = status != 200
    posted = request.POST if refused else None
    found = described(key, timezone.now(), posted=posted, errors=errors, stale=stale)
    return inplace.respond(
        request,
        JOB,
        {"job": found, "updating": maintenance.active()},
        regions={f"sched-{job}": JOB},
        status=status,
        status_text=words,
    )


def state(request, key, status_text=None, turned_on=False):
    """How a job does and when it runs next: for its own reads, and for Run now
    and Turn back on, which goes as it is used, so that Run now has the focus."""
    found = {
        "job": row(key, timezone.now()),
        "turned_on": turned_on,
        "updating": maintenance.active(),
    }
    region = f"{views.STATE}{key.job}"
    return inplace.respond(
        request, STATE, found, regions={region: STATE}, status_text=status_text
    )


def row(key, now) -> dict:
    """A job as the Runs page shows it, with its next run on the parish's
    clock."""
    entries = catalog.entries()
    (found,) = views.jobs(entries, now, only=key)
    zone = queue.parish_zone()
    due = found["next"] and schedule.moment_words(found["next"], zone, now)
    return found | {
        "name": key.job,
        "due": due and due[0].upper() + due[1:],
        "zone_name": str(zone),
        "zone_words": changes.zone_label(str(zone)),
        "module_on": registry_on(key.module),
        "set_on": settings.saved(key).on,
        "action": reverse("sync:job-settings", args=key),
        "badge_paused": views.PAUSED,
    }


def registry_on(module: str) -> bool:
    """Whether a module is on."""
    from parishkit.sync.modules.models import ModuleState

    return ModuleState.objects.filter(module=module, enabled=True).exists()


def described(key, now, *, posted=None, errors=None, stale=False) -> dict:
    """A job's whole part: its state, and its form with what is saved, or with
    what was ``posted`` and refused."""
    declared = catalog.declared(*key)
    values, default = settings.saved(key), settings.own(declared)
    shown = settings.fields(values)
    if posted is not None:
        shown |= {name: posted[name] for name in shown if name in posted}
    errors = errors or {}
    version = settings.version(values)
    if stale:
        version = posted.get("version", "")  # refused again until a reload
    return row(key, now) | {
        "title": declared.title,
        "scheduled": declared.schedule is not None,
        "fields": shown,
        "errors": errors,
        "summary": [
            {"id": f"sched-{key.job}-{name}", "field": ERRORS[name], "text": text}
            for name, text in errors.items()
        ],
        "version": version,
        "refused": posted is not None,
        "stale": stale,
        "unusable": declared.schedule is not None and bool(settings.unusable(key)),
        "days": DAYS,
        "own": settings.fields(default),
        "own_words": own_words(default),
        "means": means(key, shown, now),
        "longest": longest(key),
        "zone": changes.zone_label(changes.saved_timezone()),
    }


def own_words(default: settings.Values) -> str:
    """The module's own values, for the line beside the way back to them."""
    when = ""
    if default.schedule is not None:
        words = schedule.parse(default.schedule).words()
        # "every hour", but a day keeps its capital: "Mondays at 6:00 AM".
        when = f"{words.replace('Every', 'every', 1)}, "
    total = settings.minutes_words(default.timeout)
    stall = settings.minutes_words(default.stall_timeout)
    return f"{when}for at most {total}, or {stall} without progress"


def means(key, posted, now) -> dict:
    """What a form's choices mean, in words: the times of an interval, when the
    job would run next if they were saved, and what becomes of a missed time.
    Nothing of a choice that can't be saved, as Save says what is wrong."""
    declared, saved = catalog.declared(*key), settings.saved(key)
    on = posted.get("on") != "off"
    text = None
    if declared.schedule is not None:
        text = settings.read_schedule(posted, {})
        if text is None:
            return {}
    when = text and schedule.parse(text)
    found = {
        "times": when.times_words() if when else "",
        "missed": MISSED if when and when.every is None else "",
    }
    if (on, text) == (saved.on, saved.schedule):
        return found
    if not on:
        return found | {"next": "If you save this, it no longer runs."}
    if when is None:
        return found | {"next": AT_NEED}
    entries, zone = catalog.entries(), queue.parish_zone()
    if entries[key].paused or views.lacking(key, entries) or zone is None:
        return found  # the job's state says why none is next
    due = schedule.moment_words(when.next_due(now, zone), zone, now)
    return found | {"next": next_words(key, due)}


def next_words(key, due: str) -> str:
    """When a job would run if its form were saved."""
    if not registry_on(key.module):
        return f"Saved, and with the module on, it would run next {due}."
    return f"If you save this, it runs next {due}."


def longest(key) -> dict:
    """The most that ``means`` ever says for a job. The page keeps the room for
    it, so that no choice moves Save (UI-R-011)."""
    if catalog.declared(*key).schedule is None:
        return {"next": AT_NEED}
    return {"next": next_words(key, LONGEST), "missed": MISSED}
