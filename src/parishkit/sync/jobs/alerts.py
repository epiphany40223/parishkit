"""What needs a person's attention now, for the Dashboard (Sync UI spec,
Dashboard; #2214 task 10).

Nothing is stored for it: each alert is read from what is true as the page is
asked for, and so is gone once that is put right, without anyone dismissing
it. The notifications, which are sent once, are ``notify``'s. What an alert
reads of a job's runs is kept when old runs are deleted
(``logbook.retention``).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.urls import reverse
from django.utils import timezone

from parishkit.sync import maintenance, scheduler, updates
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.logbook import health
from parishkit.sync.modules import missing, registry
from parishkit.sync.modules.models import ModuleState

from . import graph, queue
from .graph import JobKey
from .models import JobClock, State, Step

# What says how a job is doing: whether it can do its work. That it was
# skipped, cancelled or interrupted doesn't.
BAD = (State.FAILED, State.TIMED_OUT, State.STALLED)
TOLD = (State.SUCCEEDED, *BAD)
HEALTH = {health.LOW_DISK: "Disk space is low"}
# Seconds without the database before it is said: another writer can hold it
# for a few.
TROUBLE = 30
# Seconds without any pass of the scheduler, which makes one every few, before
# it is said that it hangs. Then it sees no time and no changed schedule, so no
# job's own record tells that it is late.
SILENT = 300
# How late the scheduler may see a job's time. It looks every few seconds, and
# has seen it also where the job then waits in line or is caught up.
LATE = timedelta(minutes=10)
# It sees none during an update: while that waits for the jobs that run, for
# as long as the setting says, and then for this long.
UPDATE = timedelta(hours=1)
# Log retention makes a pass as Sync starts and then each hour. How long it may
# have made none before that is said: longer than any night that a server is off
# or a pass fails for, and never before this long after a start.
NO_RETENTION = timedelta(days=1)
FIRST_PASS = timedelta(hours=2)
# When this process began: a time that passed before it is no delay yet.
STARTED = timezone.now()


@dataclass(frozen=True)
class Alert:
    """One thing that is wrong: what, why, and where it is put right, if a page
    of Sync helps with it (else ``url`` is empty). ``id`` is the same for as
    long as it stands. ``at`` is when it came to be, if that matters."""

    id: str
    title: str
    text: str
    url: str
    action: str
    level: str = "danger"
    at: datetime | None = None


def standing(entries) -> list[Alert]:
    """Every alert that stands, those in red first."""
    running = Step.objects.filter(state=State.RUNNING)
    stuck = {
        queue.key_of(step): step for step in running if step.stuck and not step.preview
    }
    lasts = {key: last_of(key, state__in=TOLD) for key in entries}
    found = [
        *of_updates(),
        *of_scheduler(entries),
        *of_jobs(entries, stuck, lasts),
        *of_previews(entries, running),
        *of_upgrades(),
        *of_skips(entries, stuck, lasts),
        *of_references(),
        *of_storage(),
    ]
    return sorted(found, key=lambda each: each.level != "danger")


def of_updates() -> list[Alert]:
    """An update of Sync that a person has to finish, or else a newer release that
    could not be installed: as the server's updater says, until that is put right."""
    found = updates.status()
    log = "is in the log on the server, /var/log/parishkit/sync-update.log."
    if found.held:
        jobs = (
            "No job starts until it is finished."
            if maintenance.active()
            else "Sync goes on working meanwhile."
        )
        words = f"{jobs} Ask your IT administrator to finish it. What to do {log}"
        title = "An update of Sync did not finish"
        # No link: while it waits for a person, no page of Sync says more.
        return [Alert("update", title, words, "", "")]
    if not found.failed:
        return []
    words = (
        f"Sync {updates.VERSION} goes on working as before. Ask your IT administrator "
        f"to look: what went wrong {log} This message stays until an update succeeds."
    )
    title = f"Sync {found.failed} could not be installed"
    audit = reverse("sync:audit")
    return [
        Alert("release", title, words, audit, "Open Audit", "warning", found.at),
    ]


def last_of(key: JobKey, **which) -> Step | None:
    """A job's newest step of this kind, other than in a Preview."""
    every = Step.objects.filter(module=key.module, job=key.job, preview=False)
    return every.filter(**which).order_by("-pk").first()


def both(names: list[str]) -> str:
    """Names in a sentence: "A", "A and B" or "A, B and C"."""
    *most, last = names
    return f"{', '.join(most)} and {last}" if most else last


def of_scheduler(entries) -> list[Alert]:
    """Why no job runs by itself, if none does, or else which are late."""
    on = [entry for entry in entries.values() if entry.on]
    if not on:
        return []
    runs = reverse("sync:runs")
    if not scheduler.here():
        words = "Jobs run only in Sync's own container. Ask your IT administrator."
        return [Alert("here", "No job can run", words, runs, "Open Runs")]
    if scheduler.unsure() >= TROUBLE:
        words = (
            "Sync can't use its database now, and goes on trying. Until it can, what "
            "this page says of the jobs may be old. Ask your IT administrator, who "
            "checks first whether the server's disk is full."
        )
        return [Alert("database", "No job can start", words, runs, "Open Runs")]
    if scheduler.silent() >= SILENT:
        words = (
            # Without for how long: an alert whose words change is said again.
            "The part of Sync that starts the jobs has not answered for more than "
            f"{SILENT // 60} minutes. Ask your IT administrator to restart Sync."
        )
        return [Alert("silent", "No job can start", words, runs, "Open Runs")]
    zone = queue.parish_zone()
    if zone is not None:
        return of_delays(entries, zone)
    if not any(entry.schedule for entry in on):
        return []
    words = (
        "Sync doesn't know the time zone that is saved. Choose the parish's time "
        "zone again."
    )
    url = reverse("sync:settings-parish")
    return [Alert("zone", "No scheduled job can run", words, url, "Open Settings")]


def of_delays(entries, zone) -> list[Alert]:
    """The jobs whose time the scheduler should have seen and hasn't."""
    now, late = timezone.now(), LATE
    # The scheduler knows of an update until the look in which it also sees
    # which times have passed, and the flag is gone a little sooner.
    if maintenance.active() or scheduler.drain_limit() is not None:
        late = timedelta(seconds=CoreSettings.drain_limit()) + UPDATE
    clocks = {
        JobKey(clock.module, clock.job): clock for clock in JobClock.objects.all()
    }
    names, since = [], []
    for key, entry in entries.items():
        clock = clocks.get(key)
        if not (clock and entry.on and entry.schedule) or entry.paused:
            continue
        if clock.schedule != entry.schedule.text:
            continue  # It was changed just now, and counts from then.
        due = entry.schedule.next_due(clock.settled_at, zone)
        if now - max(due, STARTED) > late:
            names.append(entry.title)
            since.append(due)
    if not names:
        return []
    title = f"{both(names)} {'are' if names[1:] else 'is'} late"
    it, them = ("The first", "them") if names[1:] else ("It", "it")
    words = (
        f"{it} was due {queue.at(min(since), now, zone)}, and Sync hasn't started "
        f"{them}. Ask your IT administrator to restart Sync."
    )
    return [Alert("late", title, words, reverse("sync:runs"), "Open Runs")]


def of_jobs(entries, stuck, lasts) -> list[Alert]:
    """Each job that is paused, couldn't be stopped, or went badly the last
    time that it told; and each that was cut off since, as what it did then
    isn't known. A job that is off has none, as nobody waits for it, unless it
    couldn't be stopped: then it may be running all the same."""
    found = []
    runs = reverse("sync:runs")
    for key, entry in entries.items():
        name = f"{key.module}-{key.job}"
        if key in stuck:
            since = "may" if entry.on else "was turned off since, but may"
            words = (
                f"It {since} still be running. {queue.held_up_by_stuck(key.module)} "
                "until Sync is restarted. Ask your IT administrator to do that."
            )
            title = f"{entry.title} could not be stopped"
            found.append(Alert(f"stuck-{name}", title, words, runs, "Open Runs"))
            continue
        if not entry.on:
            continue
        last = lasts[key]
        cut = last_of(key, state=State.INTERRUPTED, started_at__isnull=False)
        if cut and last and last.pk > cut.pk:
            cut = None
        if entry.paused:
            ended = cut or last
            why = f"The last time: {ended.reason} " if ended and ended.reason else ""
            words = (
                f"It crashed three times in a row. {why}Once the cause is gone, "
                "turn it back on."
            )
            title = f"{entry.title} is paused"
            found.append(Alert(f"paused-{name}", title, words, runs, "Open Runs"))
            continue
        if last and last.state in BAD:
            title = f"{entry.title} {queue.ENDED[last.state]}"
            found.append(of_step(f"bad-{name}", title, last))
        if cut:
            title = f"{entry.title} was interrupted"
            found.append(of_step(f"cut-{name}", title, cut, level="warning"))
    return found


def of_previews(entries, running) -> list[Alert]:
    """Each job that couldn't be stopped in a Preview. Nothing waits for it,
    but it may be running."""
    keys = dict.fromkeys(
        queue.key_of(step) for step in running if step.stuck and step.preview
    )
    return [
        Alert(
            f"stuck-preview-{key.module}-{key.job}",
            f"{queue.title(key, entries)} could not be stopped in a Preview",
            "It may still be running until Sync is restarted. Jobs and other Previews "
            "go on. Ask your IT administrator to restart Sync.",
            reverse("sync:runs"),
            "Open Runs",
            level="warning",
        )
        for key in keys
    ]


def of_step(name: str, title: str, step: Step, **values) -> Alert:
    """The alert that says how one step ended, which leads to its run."""
    url = reverse("sync:run", args=[step.run_id])
    return Alert(name, title, step.reason, url, "Open run", at=step.ended_at, **values)


def of_skips(entries, stuck, lasts) -> list[Alert]:
    """The jobs skipped three times in a row: one alert for all those that
    have the same reason. None for one that waits for a paused job, which has
    an alert of its own."""
    many = JobClock.objects.filter(skips__gte=queue.SKIPS_ALERT)
    many = {JobKey(clock.module, clock.job) for clock in many}
    active = queue.active_steps() if many else {}
    found: dict[str, list[JobKey]] = {}
    for key, entry in entries.items():
        if key not in many or not entry.on or queue.waits_for_a_pause(key, entries):
            continue
        why = in_the_way(key, graph.plan([key]), entries, active, stuck, lasts)
        found.setdefault(why, []).append(key)
    url = reverse("sync:runs")
    alerts = []
    for why, keys in found.items():
        names = [entries[key].title for key in keys]
        title = (
            f"{both(names)} {'were' if names[1:] else 'was'} skipped three times in a "
            "row"
        )
        name = f"skips-{keys[0].module}-{keys[0].job}"
        alerts.append(Alert(name, title, why, url, "Open Runs", level="warning"))
    return alerts


def in_the_way(key, needs, entries, active, stuck, lasts) -> str:
    """Why a job would be skipped if its time came now, and not why it was:
    that may be over. The first cause alone, as in a skip's own reason."""
    for needed in needs:
        name = entries[needed].title
        if left := queue.stuck_in(needed.module, stuck.values()):
            return queue.still_active(queue.title(queue.key_of(left), entries), left)
        if needed == key and key in active:
            return queue.still_active(name, active[key], "is")
        if needed == key:
            break
        if not entries[needed].on:
            return f"{name} is off."
        last = lasts[needed]
        if last and last.state in BAD:
            return queue.lacks(needed, last.state, last.reason, entries)
    return "What was in the way then no longer is, so its next run can go ahead."


def of_references() -> list[Alert]:
    """Each module that is on and whose rules use something that can't be
    found, for as long as they do. One that is off runs no rule."""
    on = set(ModuleState.objects.filter(enabled=True).values_list("module", flat=True))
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
        if manifest.name in on
    ]


def sentence(words: str) -> str:
    """These words with a capital letter."""
    return words[:1].upper() + words[1:]


def of_upgrades() -> list[Alert]:
    """Each module whose settings an update couldn't take over. It is off for
    that, unless the update itself is given up (``modules.upgrades``)."""
    failed = {
        state.module: state for state in ModuleState.objects.exclude(upgrade_error="")
    }
    return [
        Alert(
            f"upgrade-{manifest.name}",
            f"{manifest.title}{'' if failed[manifest.name].enabled else ' is off'}: "
            "its settings couldn't be updated",
            sentence(failed[manifest.name].upgrade_error),
            reverse("sync:module", args=[manifest.name]),
            f"Open {manifest.title}",
        )
        for manifest in registry.all()
        if manifest.name in failed
    ]


def of_storage() -> list[Alert]:
    """That log retention has stopped, and what it found (``logbook.health``).
    How much of the disk was free then says nothing of now."""
    url = reverse("sync:settings-logs")
    found = []
    now, last = timezone.now(), health.checked()
    if now - STARTED > FIRST_PASS and (not last or now - last > NO_RETENTION):
        words = (
            "It should finish a pass every hour, and hasn't done so for some time. "
            "Until it does, old logs stay, and Sync doesn't notice if the disk fills "
            "up. Ask your IT administrator to restart Sync and to look at its logs."
        )
        title = "Old logs are no longer deleted"
        logs = reverse("sync:logs")
        found = [Alert("retention", title, words, logs, "Open Logs", level="warning")]
    return found + [
        Alert(
            each.code,
            HEALTH.get(each.code, "Log storage needs attention"),
            each.text,
            url,
            "Open Settings",
            level="warning",
        )
        for each in health.alerts()
        if not (found and each.code == health.LOW_DISK)
    ]
