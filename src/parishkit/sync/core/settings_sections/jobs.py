"""Settings' Jobs section: how many jobs run at the same time (jobs spec,
Concurrency), and how long an update waits for those that run (During an
update)."""

from parishkit.sync import inplace, scheduler
from parishkit.sync.core import changes
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import limits

from .base import Outcome, Section, number_fields

AT_ONCE = "concurrent_runs"
CHOICES = ((1, "One at a time"), (2, "Up to two"), (3, "Up to three"))
FIELDS = (
    (
        "drain_limit_minutes",
        "s-drain",
        "Wait for running jobs for up to (minutes)",
        "Most jobs end well before this, and the update goes on as soon as they "
        "have. A job that still runs then is stopped. If it was scheduled, it runs "
        "again after the update, unless its next time is near. From 10 to 120; the "
        "default is 60 minutes.",
    ),
)
# What a job needs, until one has run here: the peak that was measured with a
# parish of 1,300 families (Sync spec, Footprint).
MEASURED = 140
MIB = 1024 * 1024


def version() -> str:
    """The version of the settings as saved."""
    return inplace.fingerprint(changes.saved_numbers(changes.JOBS))


def context(request, form: dict) -> dict:
    """The fields. On a server with too little memory more than one at a time
    can't be chosen, but what was chosen before stays, and counts again on a
    larger one."""
    saved = changes.saved_numbers(changes.JOBS)
    small, chosen = limits.too_small(), CoreSettings.run_limit()
    typed = changes.typed_number(form["posted"] or {}, AT_ONCE)
    # What was submitted stays after a refusal, if it can be chosen at all.
    if typed in dict(CHOICES) and not (small and typed > 1):
        chosen = typed
    return {
        "job_fields": number_fields(FIELDS, saved, form),
        "at_once": [
            {
                "value": value,
                "words": words,
                "checked": value == chosen,
                "unavailable": small and value > 1,
            }
            for value, words in CHOICES
        ],
        "memory": memory_words(),
        "small": small_words(CoreSettings.run_limit()) if small else "",
        "lowered_at": limits.lowered_at(),
        "at_once_error": form["errors"].get(AT_ONCE, ""),
    }


def memory_words() -> str:
    """What a job needs in memory, and what the server has."""
    most, server = limits.most_used(), limits.server_memory_words()
    if most:
        words = (
            f"The most memory a job has used here is {most[0] // MIB:,} MB ({most[1]})."
        )
    else:
        words = f"A job needs about {MEASURED} MB of memory."
    return f"{words} This server has {server}." if server else words


def small_words(saved: int) -> str:
    """Why more than one at a time is unavailable."""
    need = "More than one at a time needs a server sold with 1 GB or more."
    if saved == 1:
        return need
    return f"{need} Up to {saved} was chosen before, but only one runs at a time now."


def save(posted, who: str) -> Outcome:
    """Change the settings."""
    before = CoreSettings.run_limit()
    number = changes.typed_number(posted, AT_ONCE)
    if limits.too_small() and number in (2, 3) and number != before:
        # An older page, or a server that was made smaller since.
        return {AT_ONCE: small_words(1)}, ""
    refused = changes.set_numbers(changes.JOBS, posted, actor=who)
    if refused or number == before:
        return refused, "Saved. The next update uses this limit."
    scheduler.wake()  # a job that waits for its turn may start now
    return {}, "Saved. This counts at once. Jobs that are running go on."


SECTION = Section(
    slug="jobs",
    title="Jobs",
    page="sync/settings_page_jobs.html",
    keys=tuple(field for field, _, _ in changes.JOBS.values()),
    region="jobs-region",
    template="sync/settings_jobs.html",
    version=version,
    field_ids={AT_ONCE: "s-at-once"} | {name: each for name, each, _, _ in FIELDS},
    shown=tuple(changes.JOBS),
    context=context,
    save=save,
)
