"""What needs a person's attention now, for the Dashboard (Sync UI spec,
Dashboard; #2214 task 10).

Nothing is stored for it: each alert is read from what is true as the page is
asked for, and so is gone once that is put right, without anyone dismissing
it. The notifications, which are sent once, are ``notify``'s.
"""

from dataclasses import dataclass
from itertools import groupby

from django.urls import reverse

from parishkit.sync import scheduler
from parishkit.sync.logbook import health
from parishkit.sync.modules import missing, registry
from parishkit.sync.modules.models import ModuleState

from . import graph, queue
from .models import JobClock, State, Step

# What a job's last turn can have come to, other than being skipped or
# cancelled, which says nothing of the job.
BAD = (State.FAILED, State.TIMED_OUT, State.STALLED)
TOLD = (State.SUCCEEDED, State.INTERRUPTED, *BAD)
HEALTH = {health.LOW_DISK: "Disk space is low"}


@dataclass(frozen=True)
class Alert:
    """One thing that is wrong: what, why, and where it is put right. ``id``
    is the same for as long as it stands. ``at`` is when it came to be, if
    that matters."""

    id: str
    title: str
    text: str
    url: str
    action: str
    level: str = "danger"
    at: object = None


def standing(entries) -> list[Alert]:
    """Every alert that stands, those in red first."""
    found = [
        *of_schedules(entries),
        *of_jobs(entries),
        *of_upgrades(),
        *of_skips(entries),
        *of_references(),
        *of_storage(),
    ]
    return sorted(found, key=lambda each: each.level != "danger")


def of_schedules(entries) -> list[Alert]:
    """Why no job runs by itself, if none does."""
    on = [entry for entry in entries.values() if entry.on]
    if on and not scheduler.here():
        words = "Jobs run only in Sync's own container. Ask your IT administrator."
        return [
            Alert("here", "No job can run", words, reverse("sync:runs"), "Open Runs")
        ]
    if any(entry.schedule for entry in on) and queue.parish_zone() is None:
        words = (
            "Sync doesn't know the time zone that is saved. Choose the parish's "
            "time zone again."
        )
        url = reverse("sync:settings-parish")
        return [Alert("zone", "No scheduled job can run", words, url, "Open Settings")]
    return []


def of_jobs(entries) -> list[Alert]:
    """Each job that is paused, couldn't be stopped, or went badly the last
    time. A job that is off has none: nobody waits for it."""
    found = []
    running = Step.objects.filter(state=State.RUNNING)
    stuck = {queue.key_of(step) for step in running if step.stuck}
    for key, entry in entries.items():
        if not entry.on:
            continue
        name = f"{key.module}-{key.job}"
        every = Step.objects.filter(module=key.module, job=key.job, preview=False)
        last = every.filter(state__in=TOLD).order_by("-pk").first()
        if key in stuck:
            words = (
                "It may still be running, so it won't run again until Sync is "
                "restarted. Ask your IT administrator to do that."
            )
            title = f"{entry.title} could not be stopped"
            url = reverse("sync:runs")
            found.append(Alert(f"stuck-{name}", title, words, url, "Open Runs"))
        elif entry.paused:
            why = f"The last time: {last.reason} " if last and last.reason else ""
            words = (
                f"It crashed three times in a row. {why}Once the cause is gone, "
                "turn it back on."
            )
            title = f"{entry.title} is paused"
            url = reverse("sync:runs")
            found.append(Alert(f"paused-{name}", title, words, url, "Open Runs"))
        elif last and last.state in BAD:
            title = f"{entry.title} {queue.ENDED[last.state]}"
            url = reverse("sync:run", args=[last.run_id])
            words = last.reason
            at = last.ended_at
            found.append(Alert(f"bad-{name}", title, words, url, "Open run", at=at))
    return found


def of_skips(entries) -> list[Alert]:
    """The jobs skipped three times in a row: one alert for all those that
    have the same reason. None for one that waits for a paused job."""
    many = JobClock.objects.filter(skips__gte=queue.SKIPS_ALERT)
    many = {graph.JobKey(clock.module, clock.job) for clock in many}
    skipped = []
    for key, entry in entries.items():
        needs = graph.plan([key]) if key in many and entry.on else ()
        if needs and not any(entries[needed].paused for needed in needs):
            every = Step.objects.filter(module=key.module, job=key.job, preview=False)
            last = every.filter(state=State.SKIPPED).order_by("-pk").first()
            skipped.append((last.reason if last else "", entry.title))
    found = []
    for why, jobs in groupby(sorted(skipped), key=lambda each: each[0]):
        titles = [title for _, title in jobs]
        names = (
            ", ".join(titles[:-1]) + " and " + titles[-1] if titles[1:] else titles[0]
        )
        verb = "were" if titles[1:] else "was"
        title = f"{names} {verb} skipped three times in a row"
        url = reverse("sync:runs")
        name = f"skips-{len(found)}"
        found.append(Alert(name, title, why, url, "Open Runs", level="warning"))
    return found


def of_references() -> list[Alert]:
    """Each module whose rules use something that can't be found, for as long
    as they do."""
    return [
        Alert(
            f"missing-{manifest.name}",
            f"{manifest.title} uses something that can't be found",
            f"{words} Until this is fixed, a rule that uses it fails and removes "
            "nothing.",
            reverse("sync:module", args=[manifest.name]),
            f"Open {manifest.title}",
            level="warning",
        )
        for manifest, words in missing.standing()
    ]


def of_upgrades() -> list[Alert]:
    """Each module whose settings an update couldn't take over."""
    failed = dict(
        ModuleState.objects.exclude(upgrade_error="").values_list(
            "module", "upgrade_error"
        )
    )
    return [
        Alert(
            f"upgrade-{manifest.name}",
            f"{manifest.title} is off: its settings couldn't be updated",
            f"{failed[manifest.name][:1].upper()}{failed[manifest.name][1:]}",
            reverse("sync:module", args=[manifest.name]),
            f"Open {manifest.title}",
        )
        for manifest in registry.all()
        if manifest.name in failed
    ]


def of_storage() -> list[Alert]:
    """What log retention found (``logbook.health``)."""
    url = reverse("sync:settings-logs")
    return [
        Alert(
            each.code,
            HEALTH.get(each.code, "Log storage needs attention"),
            each.text,
            url,
            "Open Settings",
            level="warning",
        )
        for each in health.alerts()
    ]
