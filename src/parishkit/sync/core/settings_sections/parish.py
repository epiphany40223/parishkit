"""Settings' Parish section: the time zone (the parish name and logo join it
with #2437)."""

from parishkit.sync import inplace
from parishkit.sync.core import changes
from parishkit.sync.core.models import CoreSettings

from .base import Outcome, Section


def version() -> str:
    """The version of the time zone as saved."""
    return inplace.fingerprint(changes.saved_timezone())


def context(request, form: dict) -> dict:
    """The zones offered, and the one typed after a refusal, else saved. If
    that isn't offered (an update dropped the saved one), the page asks for
    one: the browser would show the first as if it were saved."""
    groups = changes.zone_groups()
    zone = (form["posted"] or {}).get("timezone", CoreSettings.load().zone)
    return {
        "zone_groups": groups,
        "timezone": zone,
        "unknown_zone": all(zone != value for _, zones in groups for value, _ in zones),
    }


def save(posted, who: str) -> Outcome:
    """Change the parish time zone."""
    zone = posted.get("timezone", "")
    return (
        changes.set_timezone(zone, actor=who),
        f"Saved. Schedules run in {changes.zone_label(zone)} time.",
    )


SECTION = Section(
    slug="parish",
    title="Parish",
    page="sync/settings_page_parish.html",
    keys=("timezone",),
    region="timezone-region",
    template="sync/settings_timezone.html",
    version=version,
    field_ids={"timezone": "s-tz"},
    shown=("timezone",),
    context=context,
    save=save,
)
