"""Settings' Jobs section: how long an update waits for the jobs that run (jobs
spec, During an update). How many run at once joins it with #2214 task 11.2."""

from parishkit.sync import inplace
from parishkit.sync.core import changes

from .base import Outcome, Section, number_fields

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


def version() -> str:
    """The version of the limit as saved."""
    return inplace.fingerprint(changes.saved_numbers(changes.DRAIN))


def context(request, form: dict) -> dict:
    """The field."""
    return {
        "job_fields": number_fields(FIELDS, changes.saved_numbers(changes.DRAIN), form)
    }


def save(posted, who: str) -> Outcome:
    """Change the limit."""
    return (
        changes.set_numbers(changes.DRAIN, posted, actor=who),
        "Saved. The next update uses this limit.",
    )


SECTION = Section(
    slug="jobs",
    title="Jobs",
    page="sync/settings_page_jobs.html",
    keys=tuple(field for field, _, _ in changes.DRAIN.values()),
    region="jobs-region",
    template="sync/settings_jobs.html",
    version=version,
    field_ids={name: element for name, element, _, _ in FIELDS},
    shown=tuple(changes.DRAIN),
    context=context,
    save=save,
)
