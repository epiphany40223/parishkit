"""Settings' Logs section: log retention's limits (logging spec, Retention)."""

from parishkit.sync import inplace
from parishkit.sync.core import changes

from .base import Outcome, Section

# Each field's (posted name, element id, label, help). Each help line says
# what happens when the limit is reached.
FIELDS = (
    (
        "log_max_age_days",
        "s-log-age",
        "Keep logs for (days)",
        "Logs older than this are deleted. The default is 90 days.",
    ),
    (
        "log_size_cap_mb",
        "s-log-cap",
        "Size limit (MB)",
        "When everything Sync stores reaches this size, its oldest logs are "
        "deleted to make room. At least 100 MB; the default is 1,024 MB (1 GB).",
    ),
    (
        "audit_max_age_days",
        "s-audit-age",
        "Keep audit records for (days)",
        "Audit records older than this are deleted; nothing else removes them. "
        "The default is 730 days (two years).",
    ),
)


def version() -> str:
    """The version of the limits as saved."""
    return inplace.fingerprint(changes.saved_retention())


def context(request, form: dict) -> dict:
    """The fields with their errors and values (as typed after a refusal,
    else as saved)."""
    values = form["posted"] or changes.saved_retention()
    return {
        "retention_fields": [
            {
                "name": name,
                "id": element,
                "label": label,
                "help": help_text,
                "value": values.get(name, ""),
                "error": form["errors"].get(name, ""),
            }
            for name, element, label, help_text in FIELDS
        ]
    }


def save(posted, who: str) -> Outcome:
    """Change the three limits."""
    return (
        changes.set_retention(posted, actor=who),
        "Saved. Retention uses these limits from its next pass, within the hour.",
    )


SECTION = Section(
    slug="logs",
    title="Logs",
    page="sync/settings_page_logs.html",
    # The CoreSettings fields the posted names set.
    keys=tuple(field for field, _, _ in changes.RETENTION.values()),
    region="logs-region",
    template="sync/settings_logs.html",
    version=version,
    field_ids={name: element for name, element, _, _ in FIELDS},
    shown=tuple(changes.RETENTION),
    context=context,
    save=save,
)
