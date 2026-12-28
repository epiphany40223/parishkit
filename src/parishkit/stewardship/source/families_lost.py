"""Warn when accepted ParishSoft refreshes leave many fewer Families (#4052).

A full refresh is refused only when a count fell more than the limit (25
percent; ``loading.check_source_counts``). A smaller loss goes through, since a
real clean-up in ParishSoft can look the same, but the Families that are gone
get no email and cannot sign in. So the Administrators are told.

The operational collector decides it once a minute, after the fact, from the
count each promoted refresh recorded in its manifest. The refresh itself does
nothing for it, so this can neither slow nor fail one. The count is
``portal_eligible_families``: the Families the campaign's rule selects, who can
sign in, and of whom those with an address are mailed.

``families_lost`` finds a loss, by the rules the 25 percent check has for its
own baseline (``refreshing._trend``): the largest count of the last ``DAYS``
days, so that several small losses add up, and only counts taken under the same
Families rule and since the last loss that a person accepted.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace

from django.db.models import Subquery, Value
from django.db.models.functions import Coalesce

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)
from parishkit.stewardship.jobs.ownership import database_now

from .drop_acceptance import ACCEPTANCE_KEY

# A loss is told when it is more than this share, and at least so many Families.
PERCENT = 5
LEAST = 10
# How long a loss stays in view, and small ones add up: the 25 percent check's
# own week (``refreshing.TREND_DAYS``).
DAYS = 7
COUNT = "portal_eligible_families"
# The counts whose one-time acceptance says that the Families' loss is right.
ACCEPTED = frozenset({"family", COUNT})
# What is read of each manifest's load, besides its Families rule.
PARTS = ("derived_counts", "maximum_drop_percent", ACCEPTANCE_KEY)


@dataclass(frozen=True)
class Reading:
    """The campaign's Families after one full refresh, and when it was promoted."""

    at: datetime
    families: int


@dataclass(frozen=True)
class FamiliesLost:
    """A loss in view: the count before it, the newest, and since when.

    ``since`` is the first refresh from which on every count was that low.
    """

    before: int
    after: int
    since: datetime

    @property
    def fewer(self):
        """How many Families the campaign has lost."""
        return self.before - self.after


def _noticeable(before, after, still):
    """Whether so many Families are gone that a person must be told.

    ``still`` asks it of a loss that was told already, at half the limits, so
    that one Family more or less never ends it and starts it again.
    """
    fewer = (before - after) * (2 if still else 1)
    return fewer >= LEAST and fewer * 100 > before * PERCENT


def families_lost(readings: Sequence[Reading], now, *, still=False):
    """The loss that ``readings``, newest first, show at ``now``, or None.

    The newest count is compared with the largest of the last ``DAYS`` days and
    the one just before them. So a refresh after a long pause still has one to
    compare with, and a loss leaves view a week after the refresh that made it.
    ``still``: the loss was told, so it lasts until half of it is made good.
    """
    start = now - timedelta(days=DAYS)
    view = []
    for reading in readings:
        view.append(reading)
        if reading.at < start:
            break
    if not view:
        return None
    newest, before = view[0], max(reading.families for reading in view)
    if not _noticeable(before, newest.families, still):
        return None
    since = newest.at
    for reading in view:
        if not _noticeable(before, reading.families, still):
            break
        since = reading.at
    return FamiliesLost(before, newest.families, since)


def _manifests(now):
    """The promoted full refreshes in view, newest first, as a query.

    From the last one before the days in view, by the index of ``promoted_at``:
    rows stay for good, and this runs every minute under the work order. So it
    also takes only the few values that count from each manifest.
    """
    from parishkit.stewardship.campaigns.campaign_families import KEY

    from .snapshot_models import SourceSnapshot

    start = now - timedelta(days=DAYS)
    # Not by generation, which web may not read.
    full = SourceSnapshot.objects.filter(kind="full", state="promoted").order_by(
        "-promoted_at"
    )
    before = Subquery(full.filter(promoted_at__lt=start).values("promoted_at")[:1])
    since = Coalesce(before, Value(start, output_field=before.output_field))
    return full.filter(promoted_at__gte=since).values_list(
        "organization_id",
        "promoted_at",
        f"cursor__load__{KEY}__digest",
        *(f"cursor__load__{part}" for part in PARTS),
    )


def _readings(now):
    """The promoted full refreshes that may be compared, newest first.

    Only those of the newest one's organization and Families rule count: another
    rule selects other Families. It ends with a refresh whose loss a person
    accepted, by **Accept this change once** or by a raised limit, which is
    where the 25 percent check's own comparison starts again.
    """
    # Imported here: it brings the ParishSoft client, which web does not need
    # to load for a page.
    from .refreshing import _accepted_measures, _recorded_derived, _resets_trend

    found, scope = [], None
    for organization, at, digest, *values in _manifests(now):
        # The check's own readers take a snapshot with its manifest.
        load = dict(zip(PARTS, values, strict=True))
        snapshot = SimpleNamespace(cursor={"load": load})
        its = (organization, digest)
        scope = scope or its
        counts = _recorded_derived(snapshot)
        if its == scope and counts is not None:
            found.append(Reading(at, counts[COUNT]))
        if _resets_trend(snapshot) or _accepted_measures(snapshot) & ACCEPTED:
            break
    return found


def current_loss(now):
    """The loss to show at ``now``, or None. Ask only while its incident is open."""
    return families_lost(_readings(now), now, still=True)


def _open():
    """The open episode, as a query."""
    return OperationalIncident.objects.filter(
        kind=IncidentKind.FAMILIES_LOST, resolved_at__isnull=True
    )


def shown_loss(now):
    """The loss that System health lists, or None: while its incident is open."""
    return current_loss(now) if _open().exists() else None


def observe_families_lost():
    """Open or end the ``families_lost`` incident.

    It is told once, when it opens (the state trigger), so an open one is not
    observed again. A further loss since it opened is news: it ends the open one,
    silently, and opens another, as a further backup key change does.

    Only for a campaign that Families may still answer: once it is closed, a
    Family that is gone misses nothing.
    """
    from .health import admitted_source_scope

    require_work_order()
    scope = admitted_source_scope()
    if scope is None:
        return
    campaign = scope.campaign
    live = campaign is not None and campaign.state not in ("closed", "archived")
    now = database_now()
    readings = _readings(now) if live else []
    opened = _open().values_list("first_seen", flat=True).first()
    if opened is not None:
        if families_lost(readings, now, still=True) and not _lost_more(
            readings, opened, now
        ):
            return
        record_recovery(IncidentKind.FAMILIES_LOST)
    if families_lost(readings, now):
        # The windows are never used: the incident neither repeats nor escalates.
        record_observation(
            IncidentKind.FAMILIES_LOST, IncidentLevel.WARNING, policy=IncidentPolicy()
        )


def _lost_more(readings, opened, now):
    """Whether as large a loss came on top of the one that ``opened`` told.

    The newest count is compared with the one the incident opened with, or the
    oldest in view when that is no longer compared.
    """
    told = next((each for each in readings if each.at <= opened), readings[-1])
    return families_lost([readings[0], told], now) is not None
