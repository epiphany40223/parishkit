"""One complete shared-client load, ready for fenced staging but not promotion."""

import logging
import os
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from parishkit.config import ConfigError
from parishkit.parishsoft import (
    ORGANIZATION_FIELDS,
    load_families_and_members,
    load_funds,
)
from parishkit.parishsoft_pagination import (
    ShiftedSourceScan,
    SourceLoadBudgetExceeded,
)
from parishkit.parishsoft_source import (
    CoherentParishSoftClient,
    SourceOrganizationMismatch,
)
from parishkit.stewardship.campaigns import campaign_families
from parishkit.stewardship.observability import debug_logging_enabled

from .canonical import InvalidSourcePayload
from .corpus import KINDS, LATER_KINDS, normalize_core
from .count_names import DERIVED_COUNTS, TREND_COLLECTIONS
from .drop_examples import counted_keys
from .giving import ADJUSTMENTS, FUND_NAME_LIMIT, load_giving
from .windows import RefreshWindow

# The closed names a refusal may report: a record collection, a derived count,
# or "empty" for a load with no Families or Members.
LOSS_MEASURES = frozenset({*TREND_COLLECTIONS, *DERIVED_COUNTS, "empty"})

DEFAULT_MAXIMUM_DROP_PERCENT = 25
# Operator override for one refresh that must accept a known large change,
# such as a parish inactivating many Families at once. It is read from the
# worker's environment (see the deployment runbook) rather than the deployment
# YAML, which is fixed once provisioned. 100 accepts any drop; only a load
# with no Families or Members is still refused.
DROP_OVERRIDE_VARIABLE = "PARISHKIT_SOURCE_MAX_DROP_PERCENT"
# Where a full load's evidence records its Member contact list coverage.
CONTACT_COVERAGE_KEY = "member_contacts"
# Where a load's evidence records a ParishSoft key that reaches several
# organizations (#1554): ``{"reached": N, "skipped": {collection: count},
# "families_without_members": F}``, counts only. A key that reaches only the
# configured organization records nothing here, so its evidence is exactly as
# before.
ORGANIZATIONS_KEY = "other_organizations"
# Where a load's evidence records in-period giving left out because it names
# a Member or Family the load does not hold, under a key that reaches one
# organization (#2921): ``{"pledge": {"count": N, "records": [...]},
# "contribution": {...}}``, each with how many such records and a
# description of the first ``UNLISTED_RECORD_LIMIT`` (``giving._unlisted``:
# ParishSoft record id, date, fund ID and name, the Family and Member DUIDs
# it names and a contribution's amount), so staff can find them in
# ParishSoft. A load with none records nothing here, so its evidence is
# exactly as before.
UNLISTED_GIVING_KEY = "unlisted_giving"
UNLISTED_RECORD_LIMIT = 20
# The description fields the log may carry: numbers and dates only.
UNLISTED_LOGGED_FIELDS = ("id", "date", "fund", "family", "member")
# Where a load's evidence records Ministry memberships ParishSoft holds more
# than once, joined into one (#4157): ``{"count": N, "records": [...]}``, how
# many Members and Ministries, and the first ``DOUBLED_RECORD_LIMIT`` by
# Ministry and Member: the Member's DUID, the Ministry's ID and its name, so
# staff can delete the extra row in ParishSoft. A load with none records
# nothing here, so its evidence is exactly as before.
DOUBLED_MEMBERSHIPS_KEY = "doubled_memberships"
DOUBLED_RECORD_LIMIT = 20
# The description fields the log may carry: numbers only.
DOUBLED_LOGGED_FIELDS = ("member", "ministry")
# The longest Ministry name such a description keeps.
MINISTRY_NAME_LIMIT = 200
# Where a load's evidence records gifts and pledges kept although ParishSoft
# holds them in an odd form (#4166): ``{word: {"count": N, "records": [...]}}``
# per ``giving.ADJUSTMENTS`` word that has any, with the first
# ``ADJUSTED_RECORD_LIMIT`` ParishSoft record ids. Numbers only, so the log
# line carries it as it is. A load with none records nothing here.
ADJUSTED_GIVING_KEY = "adjusted_giving"
ADJUSTED_RECORD_LIMIT = 20
# Where every full load's evidence records the configured organization's
# cleaned ParishSoft name (#1554): ``{"name": "..."}``, or ``{"name": null}``
# when ParishSoft reports none. Display text only; the ID stays the identity.
ORGANIZATION_KEY = "organization"
# Where a load's evidence records the collections it read again in place
# because their scan shifted (#2910): ``{collection: count}``, counts only,
# and only when there was at least one.
SHIFT_REREADS_KEY = "shift_rereads"
# The closed collection names a skip count may name: the collections whose
# records name their organization, and the contact rows dropped with them.
ORGANIZATION_COLLECTIONS = frozenset(
    {collection for _, collection in ORGANIZATION_FIELDS.values()}
    | {"member_contactinfos"}
)


def organization_evidence(client):
    """The load evidence for a key that reaches several organizations, or {}.

    ``client`` has validated the organization and read the collections; its
    skip counts are per collection (``parishsoft.ORGANIZATION_FIELDS``), and
    ``families_without_members`` is what ``load_full_source`` counted.
    Counts only: no other organization's ID or name, and no parish data. A
    refresh asks again after its WorkGroup read, so its evidence counts that
    list too.
    """
    reached = client.organizations_reached or 0
    if reached < 2:
        return {}
    return {
        ORGANIZATIONS_KEY: {
            "reached": reached,
            "skipped": dict(sorted(client.other_organization_skipped.items())),
            "families_without_members": client.families_without_members,
        }
    }


def shift_reread_evidence(client):
    """The load evidence of collections read again because they shifted, or {}.

    ``{SHIFT_REREADS_KEY: {collection: count}}`` from the client's
    ``shift_rereads`` (#2910): counts only, under the closed collection
    names. A load that re-read nothing records nothing here, so its evidence
    is exactly as before.
    """
    rereads = getattr(client, "shift_rereads", None) or {}
    return {SHIFT_REREADS_KEY: dict(sorted(rereads.items()))} if rereads else {}


def shift_reread_reporter(task_id):
    """The coherent client's ``on_shift_reread`` hook for one load (#2910).

    Each in-place re-read of a shifted collection logs a WARNING
    ``source_provider_failed`` line in the process log carrying
    ``source_reread`` (the check that failed, the collection and "re-read
    n of m"), so an operator sees which collection changed while it was
    being read even when a re-read then succeeds. A shifted scan that is
    not read again logs the same line carrying ``source_reread_stop``
    instead (the check, the collection, the stop reason and the re-reads
    made), with the load's time limit and elapsed seconds when its time
    bound stopped it. The failed attempt's own ``source_shift`` line
    (``failures.emit_shift``) and durable failure entry stay the refresh's,
    written only when the load fails.
    """
    from parishkit.stewardship.observability import Event, emit

    def report(check, collection, reread, rereads, stop=None, **seconds):
        """Log one re-read or stop; closed words and counts, never parish data."""
        if stop is None:
            detail = {"source_reread": (check, collection, reread, rereads)}
        else:
            # ``seconds`` is the time stop's limit_seconds and elapsed_seconds.
            detail = {
                "source_reread_stop": (check, collection, stop, reread),
                **seconds,
            }
        emit(
            Event.SOURCE_PROVIDER_FAILED,
            level=logging.WARNING,
            task_id=task_id,
            **detail,
        )

    return report


def organization_name_evidence(client):
    """The load evidence naming the configured organization (#1554).

    ``client`` has validated the organization, which set its cleaned
    ``organization_name`` (``parishsoft_source.organization_name``).
    """
    name = getattr(client, "organization_name", None)
    return {ORGANIZATION_KEY: {"name": name if type(name) is str else None}}


def recorded_organization_name(cursor):
    """The organization name a snapshot cursor recorded, or None (#1554).

    None too for a snapshot recorded before the name was (no
    ``ORGANIZATION_KEY``) and for any malformed value.
    """
    load = cursor.get("load") if type(cursor) is dict else None
    value = load.get(ORGANIZATION_KEY) if type(load) is dict else None
    name = value.get("name") if type(value) is dict and set(value) == {"name"} else None
    return name if type(name) is str and name else None


def snapshot_organization(snapshot_id=None):
    """``(organization ID, name)`` of a snapshot's load, or None (#1554).

    ``snapshot_id`` names the snapshot (a setup load's); None reads the
    current one. The name is None when the load recorded none. One query.
    """
    from .snapshot_models import SourceCurrent, SourceSnapshot

    field = f"cursor__load__{ORGANIZATION_KEY}"
    if snapshot_id is None:
        rows = SourceCurrent.objects.values_list(
            "snapshot__organization_id", f"snapshot__{field}"
        )
    else:
        rows = SourceSnapshot.objects.filter(pk=snapshot_id).values_list(
            "organization_id", field
        )
    row = rows.first()
    if row is None or row[0] is None:
        return None
    return row[0], recorded_organization_name({"load": {ORGANIZATION_KEY: row[1]}})


def log_organizations(evidence, *, task_id):
    """Log a load's final other-organization counts once (#1554).

    Called by each loader with the evidence it records, after every read
    (a refresh's WorkGroup list included), so the log and the snapshot agree.
    Nothing is logged for a key that reaches one organization.
    """
    from parishkit.stewardship.observability import Event, emit

    value = valid_organizations(evidence.get(ORGANIZATIONS_KEY))
    if value is not None:
        emit(Event.TASK_STARTED, task_id=task_id, source_organizations=value)


def valid_organizations(value):
    """``value`` when it has the ``ORGANIZATIONS_KEY`` evidence's exact shape."""
    if (
        type(value) is dict
        and set(value) == {"reached", "skipped", "families_without_members"}
        and type(value["reached"]) is int
        and value["reached"] >= 2
        and type(value["families_without_members"]) is int
        and value["families_without_members"] >= 0
        and type(value["skipped"]) is dict
        and all(
            name in ORGANIZATION_COLLECTIONS and type(count) is int and count >= 0
            for name, count in value["skipped"].items()
        )
    ):
        return value
    return None


def recorded_organizations(cursor):
    """The ``ORGANIZATIONS_KEY`` evidence a snapshot cursor recorded, or None.

    Checked for its exact shape, as System health and the Integrations page
    show it (``reached`` organizations and the ``skipped`` total).
    """
    load = cursor.get("load") if type(cursor) is dict else None
    return valid_organizations(
        load.get(ORGANIZATIONS_KEY) if type(load) is dict else None
    )


def snapshot_organizations(snapshot_id=None):
    """What a snapshot's load recorded about other organizations, or None.

    ``snapshot_id`` names the snapshot (a setup load's); None reads the
    current one. Returns ``{"reached": N, "skipped": total, "organization":
    label}``, the counts the Integrations page, the setup load's result and
    System health show (#1554), with the loaded organization named as
    ``organization_names.organization_label`` names it; or None for a key
    that reaches only the configured organization, a snapshot recorded
    before this, or no snapshot. One query.
    """
    from .organization_names import organization_label
    from .snapshot_models import SourceCurrent, SourceSnapshot

    fields = (
        f"cursor__load__{ORGANIZATIONS_KEY}",
        "organization_id",
        f"cursor__load__{ORGANIZATION_KEY}",
    )
    if snapshot_id is None:
        rows = SourceCurrent.objects.values_list(
            *(f"snapshot__{field}" for field in fields)
        )
    else:
        rows = SourceSnapshot.objects.filter(pk=snapshot_id).values_list(*fields)
    row = rows.first()
    if row is None:
        return None
    others, organization, name = row
    value = recorded_organizations({"load": {ORGANIZATIONS_KEY: others}})
    if value is None or organization is None:
        return None
    return {
        "reached": value["reached"],
        "skipped": sum(value["skipped"].values()),
        "organization": organization_label(
            organization,
            recorded_organization_name({"load": {ORGANIZATION_KEY: name}}),
        ),
    }


def unlisted_giving_evidence(giving):
    """The load evidence for giving left out for an unlisted owner, or {}.

    ``giving`` is ``load_giving``'s ``GivingResult``; each kind keeps its
    count and the first ``UNLISTED_RECORD_LIMIT`` records' descriptions
    (``giving._unlisted``). Nothing is recorded when it left nothing out
    (#2921).
    """
    kinds = {
        "pledge": giving.unlisted_pledges,
        "contribution": giving.unlisted_contributions,
    }
    if not any(kinds.values()):
        return {}
    return {
        UNLISTED_GIVING_KEY: {
            kind: {
                "count": len(records),
                "records": [dict(record) for record in records[:UNLISTED_RECORD_LIMIT]],
            }
            for kind, records in kinds.items()
        }
    }


def _valid_unlisted_record(record, kind, *, logged):
    """Whether ``record`` is one ``giving._unlisted`` description.

    ``logged`` checks the log's form, without the fund name and amount.
    """

    def positive(value):
        """A ParishSoft identifier: a positive provider integer."""
        return type(value) is int and 1 <= value < 2**31

    fields = set(UNLISTED_LOGGED_FIELDS)
    if not logged:
        fields |= {"fund_name", *(("amount",) if kind == "contribution" else ())}
    if type(record) is not dict or set(record) != fields:
        return False
    try:
        day = (
            date.fromisoformat(record["date"]) if type(record["date"]) is str else None
        )
    except ValueError:
        day = None
    name, amount = record.get("fund_name"), record.get("amount")
    return (
        day is not None
        and day.isoformat() == record["date"]
        and positive(record["id"])
        and positive(record["fund"])
        and all(
            record[key] is None or positive(record[key]) for key in ("family", "member")
        )
        and (name is None or (type(name) is str and 0 < len(name) <= FUND_NAME_LIMIT))
        and (
            amount is None
            or (
                type(amount) is str and re.fullmatch(r"-?[0-9]{1,20}\.[0-9]{2}", amount)
            )
        )
    )


def valid_unlisted_giving(value, *, logged=False):
    """``value`` when it has the ``UNLISTED_GIVING_KEY`` evidence's exact shape.

    At least one record in all, and per kind a count and at most
    ``UNLISTED_RECORD_LIMIT`` descriptions with distinct record ids, no
    more than the count. ``logged`` checks the log line's form
    (``logged_unlisted_giving``).
    """

    def valid_kind(kind, entry):
        """One kind's ``{"count", "records"}``."""
        return (
            type(entry) is dict
            and set(entry) == {"count", "records"}
            and type(entry["count"]) is int
            and type(entry["records"]) is list
            and len(entry["records"]) <= min(entry["count"], UNLISTED_RECORD_LIMIT)
            and all(
                _valid_unlisted_record(record, kind, logged=logged)
                for record in entry["records"]
            )
            and len({record["id"] for record in entry["records"]})
            == len(entry["records"])
        )

    if (
        type(value) is dict
        and set(value) == {"pledge", "contribution"}
        and all(valid_kind(kind, entry) for kind, entry in value.items())
        and value["pledge"]["count"] + value["contribution"]["count"] > 0
    ):
        return value
    return None


def logged_unlisted_giving(value):
    """The log line's form of valid ``UNLISTED_GIVING_KEY`` evidence.

    Numbers and dates only (#2921): each record's id, date, fund ID and the
    Family and Member DUIDs it names, never the fund name or an amount.
    """
    return {
        kind: {
            "count": entry["count"],
            "records": [
                {field: record[field] for field in UNLISTED_LOGGED_FIELDS}
                for record in entry["records"]
            ],
        }
        for kind, entry in value.items()
    }


def _unbounded_usd(amount):
    """A validated ``-?digits.dd`` amount beyond Money's bound, shown like usd().

    Same form as ``presentation.usd`` ("-$1,000,000,000.00"): minus first,
    dollars grouped, two-digit cents.
    """
    value = Decimal(amount)
    return f"{'-' if value < 0 else ''}${abs(value):,.2f}"


def snapshot_unlisted_giving():
    """What the current snapshot's load left out for an unlisted owner, or None.

    For System health's ParishSoft panel (#2921): ``total``, the records
    left out, and per kind (``pledge``, ``contribution``) its ``count`` and
    ``records`` as staff can find them in ParishSoft, each with its
    ``date`` (a date), ``fund`` (its name, else "an unnamed fund"), ``family`` and
    ``member`` DUIDs (None for none) and, for a contribution, its
    ``amount`` as shown money. None when the load left nothing out,
    recorded nothing (a snapshot from before this), or there is no current
    snapshot. One query.
    """
    from django.utils.translation import gettext as _

    from parishkit.stewardship.campaigns.domain import Money
    from parishkit.stewardship.web.presentation import usd

    from .snapshot_models import SourceCurrent

    def shown(record):
        """One record in staff terms."""
        amount = record.get("amount")
        if amount is not None:
            try:
                amount = usd(Money.from_string(amount))
            except ValueError:
                amount = _unbounded_usd(amount)
        return {
            "date": date.fromisoformat(record["date"]),
            # A fund is named, never shown by its ID (ui-conventions).
            "fund": record["fund_name"] or _("an unnamed fund"),
            "family": record["family"],
            "member": record["member"],
            "amount": amount,
        }

    row = SourceCurrent.objects.values_list(
        f"snapshot__cursor__load__{UNLISTED_GIVING_KEY}", flat=True
    ).first()
    value = valid_unlisted_giving(row)
    if value is None:
        return None
    return {
        "total": value["pledge"]["count"] + value["contribution"]["count"],
        # For the notice's "only the first N" line, so it cannot drift.
        "limit": UNLISTED_RECORD_LIMIT,
        **{
            kind: {
                "count": entry["count"],
                "records": [shown(record) for record in entry["records"]],
            }
            for kind, entry in value.items()
        },
    }


def log_unlisted_giving(evidence, *, task_id):
    """Log a WARNING when a load left giving out for an unlisted owner (#2921).

    Called by each loader with the evidence it records, once per load. The
    line carries ``logged_unlisted_giving``'s numbers and dates only, so the
    operator can match the records with the page's description.
    """
    from parishkit.stewardship.observability import Event, emit

    value = valid_unlisted_giving(evidence.get(UNLISTED_GIVING_KEY))
    if value is not None:
        emit(
            Event.TASK_STARTED,
            level=logging.WARNING,
            task_id=task_id,
            source_unlisted_giving=logged_unlisted_giving(value),
        )


def adjusted_giving_evidence(giving):
    """The load evidence for odd gifts and pledges it kept, or {} (#4166).

    ``giving`` is ``load_giving``'s ``GivingResult``.
    """
    if not giving.adjusted:
        return {}
    return {
        ADJUSTED_GIVING_KEY: {
            word: {"count": len(ids), "records": list(ids[:ADJUSTED_RECORD_LIMIT])}
            for word, ids in giving.adjusted.items()
        }
    }


def valid_adjusted_giving(value):
    """``value`` when it has the ``ADJUSTED_GIVING_KEY`` evidence's exact shape."""

    def valid_entry(entry):
        """One word's count and its first distinct record ids."""
        return (
            type(entry) is dict
            and set(entry) == {"count", "records"}
            and type(entry["count"]) is int
            and type(entry["records"]) is list
            and 1 <= len(entry["records"]) <= min(entry["count"], ADJUSTED_RECORD_LIMIT)
            and all(type(key) is int and 1 <= key < 2**31 for key in entry["records"])
            and len(set(entry["records"])) == len(entry["records"])
        )

    if (
        type(value) is dict
        and value
        and set(value) <= set(ADJUSTMENTS)
        and all(valid_entry(entry) for entry in value.values())
    ):
        return value
    return None


def log_adjusted_giving(evidence, *, task_id):
    """Log a WARNING when a load kept odd gifts or pledges (#4166).

    Called by each loader with the evidence it records, once per load. The
    line carries counts and ParishSoft record ids, never a name or an amount.
    """
    from parishkit.stewardship.observability import Event, emit

    value = valid_adjusted_giving(evidence.get(ADJUSTED_GIVING_KEY))
    if value is not None:
        emit(
            Event.TASK_STARTED,
            level=logging.WARNING,
            task_id=task_id,
            source_adjusted_giving=value,
        )


def doubled_membership_evidence(doubled, ministries):
    """The load evidence for memberships ParishSoft holds twice, or {}.

    ``doubled`` is the set of (Ministry ID, Member DUID) that
    ``normalize_core`` filled, ``ministries`` the corpus's Ministries by key,
    for their names (#4157).
    """
    if not doubled:
        return {}
    records = []
    for ministry, member in sorted(doubled)[:DOUBLED_RECORD_LIMIT]:
        name = ministries[str(ministry)].get("name")
        records.append(
            {
                "member": member,
                "ministry": ministry,
                "ministry_name": name[:MINISTRY_NAME_LIMIT] if name else None,
            }
        )
    return {DOUBLED_MEMBERSHIPS_KEY: {"count": len(doubled), "records": records}}


def valid_doubled_memberships(value, *, logged=False):
    """``value`` when it has the ``DOUBLED_MEMBERSHIPS_KEY`` evidence's shape.

    ``logged`` checks the log line's form (``logged_doubled_memberships``),
    without the Ministry's name.
    """
    fields = {*DOUBLED_LOGGED_FIELDS, *(() if logged else ("ministry_name",))}

    def valid_record(record):
        """One Member and Ministry, by ParishSoft's positive numbers."""
        if type(record) is not dict or set(record) != fields:
            return False
        name = record.get("ministry_name")
        return all(
            type(record[field]) is int and 1 <= record[field] < 2**31
            for field in DOUBLED_LOGGED_FIELDS
        ) and (
            name is None or (type(name) is str and 0 < len(name) <= MINISTRY_NAME_LIMIT)
        )

    if (
        type(value) is dict
        and set(value) == {"count", "records"}
        and type(value["count"]) is int
        and type(value["records"]) is list
        and 1 <= len(value["records"]) <= min(value["count"], DOUBLED_RECORD_LIMIT)
        and all(valid_record(record) for record in value["records"])
        and len({(record["ministry"], record["member"]) for record in value["records"]})
        == len(value["records"])
    ):
        return value
    return None


def logged_doubled_memberships(value):
    """The log line's form of valid ``DOUBLED_MEMBERSHIPS_KEY`` evidence."""
    return {
        "count": value["count"],
        "records": [
            {field: record[field] for field in DOUBLED_LOGGED_FIELDS}
            for record in value["records"]
        ],
    }


def snapshot_doubled_memberships():
    """The doubled memberships the current snapshot's load joined, or None.

    For System health's ParishSoft panel (#4157): the ``count``, the
    ``limit`` of those described, and ``records``, each with the ``member``
    DUID and the ``ministry`` by name. None when there were none, or without
    a current snapshot. One query.
    """
    from django.utils.translation import gettext as _

    from .snapshot_models import SourceCurrent

    row = SourceCurrent.objects.values_list(
        f"snapshot__cursor__load__{DOUBLED_MEMBERSHIPS_KEY}", flat=True
    ).first()
    value = valid_doubled_memberships(row)
    if value is None:
        return None
    return {
        "count": value["count"],
        "limit": DOUBLED_RECORD_LIMIT,
        "records": [
            {
                "member": record["member"],
                # A Ministry is named, never shown by its ID (ui-conventions).
                "ministry": record["ministry_name"] or _("an unnamed Ministry"),
            }
            for record in value["records"]
        ],
    }


def log_doubled_memberships(evidence, *, task_id):
    """Log a WARNING when a load joined doubled memberships (#4157).

    Called by each loader with the evidence it records, once per load. The
    line carries numbers only, never a name.
    """
    from parishkit.stewardship.observability import Event, emit

    value = valid_doubled_memberships(evidence.get(DOUBLED_MEMBERSHIPS_KEY))
    if value is not None:
        emit(
            Event.TASK_STARTED,
            level=logging.WARNING,
            task_id=task_id,
            source_doubled_memberships=logged_doubled_memberships(value),
        )


def _families_left_without_members(data, client):
    """How many loaded Families kept none of their Members (#1554).

    Such a Family's Members were all another organization's. It is kept, as
    the request scope returned it; only the count is logged.
    """
    with_members = {member.get("familyDUID") for member in data.members.values()}
    return len(
        {
            duid
            for duid in client.other_organization_families
            if duid in data.families and duid not in with_members
        }
    )


def maximum_drop_percent():
    """The loss threshold in effect: the override when valid, else the default.

    An unset, blank or malformed override keeps the default, so a typo can
    never switch the guard off.
    """
    value = os.environ.get(DROP_OVERRIDE_VARIABLE, "").strip()
    if value.isascii() and value.isdigit() and 0 <= int(value) <= 100:
        return int(value)
    return DEFAULT_MAXIMUM_DROP_PERCENT


class DestructiveSourceChange(InvalidSourcePayload):
    """Complete-looking source data unexpectedly removes core parish records.

    ``loss`` names which count fell, from ``LOSS_MEASURES``, with its before
    and after values: the first failing count, or "empty". ``checks`` holds
    every count the load was checked on (``CountCheck``), failing or not, so
    the refusal can record all of them (ADM-13). These are counts, never
    record values, so the refusal can be logged in ordinary output for the
    operator.

    ``counted`` is the refused load's ``drop_examples.counted_keys`` (keys
    only), from which the worker records a few example Families with the
    refusal (ADM-13 PR 5c). Unlike the counts it identifies parish records,
    so it is never logged: it stays in memory until the refusal is recorded.
    """

    def __init__(self, message, *, measure=None, before=None, after=None, checks=()):
        """Keep the closed measure name and counts alongside the fixed message."""
        super().__init__(message)
        self.loss = (measure, before, after) if measure in LOSS_MEASURES else None
        self.checks = tuple(check for check in checks if isinstance(check, CountCheck))
        self.counted = {}


@dataclass(frozen=True)
class CountCheck:
    """One count a load was checked on (ADM-13, #530).

    ``measure`` is a record collection or derived count name; ``before`` is
    the baseline compared with (``None`` before the first promoted load);
    ``after`` is this load's value; ``limit_percent`` is the loss allowed;
    ``failed`` says whether it fell too far. Counts only, never parish data.
    """

    measure: str
    before: int | None
    after: int
    limit_percent: int
    failed: bool


@dataclass(frozen=True)
class SourceLoad:
    """Validated collections and nonprivate completeness evidence for one attempt."""

    corpus: dict
    counts: dict
    evidence: dict


def _valid_limit(maximum_drop_percent):
    """Refuse a threshold that is not a whole percent from 0 to 100."""
    if type(maximum_drop_percent) is not int or not 0 <= maximum_drop_percent <= 100:
        raise ValueError("The source loss threshold must be between 0 and 100 percent.")


def _fell(before, after, maximum_drop_percent):
    """Whether a nonzero count fell to zero or by more than the percent.

    A threshold of 100 accepts every drop. Below that, even a count of one or
    two falling to zero is refused: on a tiny parish that is still a loss of
    every such record, which the operator must accept explicitly. The SQL
    guard on stewardship_source_drop_count applies the same rule.
    """
    return bool(
        maximum_drop_percent < 100
        and before
        and (not after or (before - after) * 100 > before * maximum_drop_percent)
    )


def _checks(names, before, after, maximum_drop_percent):
    """Check each named count of ``after`` against ``before`` (``None``: none)."""
    return [
        CountCheck(
            name,
            None if before is None else before[name],
            after[name],
            maximum_drop_percent,
            before is not None
            and _fell(before[name], after[name], maximum_drop_percent),
        )
        for name in names
    ]


def count_checks(counts, *, previous_full_counts, maximum_drop_percent=25):
    """Check each record collection against the last full baseline.

    Giving is excluded: its scope intentionally changes with campaign windows,
    and records can legitimately decrease after adjustments. Contact/address
    edits likewise do not imply lost core identities. This is a validation
    threshold, never permission to truncate a collection or bypass completeness.
    Missing counts (``None``) give no checks; the caller refuses them as empty.
    A baseline promoted before a collection was added (``LATER_KINDS``)
    may lack its count; this load's counts never may.
    """
    _valid_limit(maximum_drop_percent)
    for values, optional in (
        (counts, set()),
        (previous_full_counts, set(LATER_KINDS)),
    ):
        if values is not None and (
            type(values) is not dict
            or not set(KINDS) - optional <= set(values) <= set(KINDS)
            or any(type(value) is not int or value < 0 for value in values.values())
        ):
            raise InvalidSourcePayload("Source count evidence is incomplete.")
    if counts is None:
        return []
    return _checks(
        TREND_COLLECTIONS, previous_full_counts, counts, maximum_drop_percent
    )


def derived_checks(counts, *, baseline_counts, maximum_drop_percent=25):
    """Check each derived count against the baseline from ``derived_baseline``.

    ``counts`` are this load's ``derived_counts``; ``baseline_counts`` is
    ``None`` before the first promotion.
    """
    _valid_limit(maximum_drop_percent)
    if baseline_counts is not None and not valid_derived_counts(baseline_counts):
        raise InvalidSourcePayload("Source count evidence is incomplete.")
    return _checks(DERIVED_COUNTS, baseline_counts, counts, maximum_drop_percent)


def refuse_drops(checks, *, empty=False):
    """Raise ``DestructiveSourceChange`` carrying every check if the load fails.

    A load with no Families or no Members is refused at any threshold;
    otherwise the first failing count names the refusal, and the message says
    whether a record or an eligibility count fell.
    """
    if empty:
        raise DestructiveSourceChange(
            "Source Family/Member corpus is unexpectedly empty.",
            measure="empty",
            before=None,
            after=0,
            checks=checks,
        )
    failed = next((check for check in checks if check.failed), None)
    if failed is not None:
        raise DestructiveSourceChange(
            "Source corpus exceeds the permitted count loss."
            if failed.measure in TREND_COLLECTIONS
            else "Source eligibility exceeds the permitted count loss.",
            measure=failed.measure,
            before=failed.before,
            after=failed.after,
            checks=checks,
        )


def _empty(counts):
    """Whether a load has no Families or no Members (or no counts at all)."""
    return counts is None or counts["family"] == 0 or counts["member"] == 0


def derived_counts(corpus):
    """Count eligibility-bearing facts of one corpus (``DERIVED_COUNTS``).

    Portal-eligible, email-eligible and active-head Families come from the
    normalized Family rows; valid-email contacts from every contact row. The
    same function counts a new load and the current promoted snapshot, so the
    two sides of the comparison cannot be defined differently. Each count is
    the size of ``drop_examples.counted_keys``'s set, which the example
    Families of a refusal are chosen from (ADM-13 PR 5c).
    """
    counted = counted_keys(corpus)
    return {name: len(counted[name]) for name in DERIVED_COUNTS}


def valid_derived_counts(value):
    """Whether ``value`` is complete ``derived_counts`` evidence."""
    return (
        type(value) is dict
        and set(value) == set(DERIVED_COUNTS)
        and all(type(count) is int and count >= 0 for count in value.values())
    )


def derived_baseline(*candidates):
    """Combine the last full and current snapshots' derived counts into one baseline.

    Each count takes the larger of the available values. A drop is refused
    when it exceeds the threshold from either snapshot, and comparing with
    the larger one is exactly that check. The last full snapshot bounds the
    loss accumulated over a series of deltas, as it does for record counts.
    The current snapshot catches a full load that drops below a delta that
    grew. Missing or malformed evidence is skipped, and ``None`` means there
    is nothing to compare with.
    """
    usable = [value for value in candidates if valid_derived_counts(value)]
    if not usable:
        return None
    return {name: max(value[name] for value in usable) for name in DERIVED_COUNTS}


# A full load is refused as a shifted scan when the Members its contact list
# left out rise above the last full refresh's count by more than this margin
# (#387 M4): CONTACT_MISSING_MARGIN Members, or CONTACT_MISSING_MARGIN_PERCENT
# of the Members searched, whichever is larger (128 of 6,400). The list is
# read in pages of 500 rows, so a list that lost a whole page is far past the
# margin, while ordinary change between two full refreshes (a handful of
# Members added or inactivated, whom the list may legitimately omit) stays
# well inside it; one Production parish's count held exactly steady over 12
# full loads. Erring wide matters because a refusal blocks every full
# refresh until the count recovers or an operator raises the drop limit,
# while a missed short list costs little: each left-out Member still gets a
# contact row from its own search row.
CONTACT_MISSING_MARGIN = 10
CONTACT_MISSING_MARGIN_PERCENT = 2


def member_contact_coverage(members, contactinfos):
    """How completely the Member contact list covered the Members searched.

    ``members`` and ``contactinfos`` are the shared loader's dictionaries,
    both keyed by Member identifier. Returns counts only, never identifiers:
    ``members`` searched, ``contact_infos`` the contact list returned, and
    ``missing``, the searched Members the contact list left out. A Member
    left out still gets a contact row built from its search row's contact
    fields, which is why the normalized corpus cannot show this.
    """
    return {
        "members": len(members),
        "contact_infos": len(contactinfos),
        "missing": len(members.keys() - contactinfos.keys()),
    }


def contact_missing_allowance(members):
    """How many more left-out Members than the baseline a full load may have."""
    return max(CONTACT_MISSING_MARGIN, members * CONTACT_MISSING_MARGIN_PERCENT // 100)


# The names of a ShortContactList's counts, in the order its ``coverage``
# tuple holds them; the process log reports them under these names.
CONTACT_COVERAGE_FIELDS = (
    "members",
    "contact_infos",
    "missing",
    "baseline_missing",
    "allowance",
)


class ShortContactList(ShiftedSourceScan):
    """A full load's contact list left out too many more Members (#387 M4).

    Retried like any shifted scan. ``coverage`` holds the counts the refusal
    was decided on, in ``CONTACT_COVERAGE_FIELDS`` order, so the operator can
    tell a cut-short list from a real ParishSoft change in ordinary output:
    counts only, never identifiers.
    """

    def __init__(self, message, *, coverage):
        """Keep the refusal's counts alongside the fixed message."""
        super().__init__(
            message, check="contact_list_short", collection="member_contactinfos"
        )
        self.coverage = coverage


def check_member_contact_coverage(
    coverage, *, previous_missing, maximum_drop_percent=DEFAULT_MAXIMUM_DROP_PERCENT
):
    """Refuse a full load whose contact list looks cut short (#387 M4).

    ``members/contact/list`` reports no total or row ordinal to check its
    pages against, and ParishSoft legitimately leaves some Members out of it
    (inactive ones, mostly), so neither a total nor "every Member present"
    can be required. Instead the count left out is compared with the last
    promoted full refresh's (``previous_missing``): a rise past
    ``contact_missing_allowance`` is a retryable ``ShiftedSourceScan``.

    With no recorded baseline (``None``: the first full loads after this
    check was added, or setup's first load) the coverage is only recorded.
    An operator who raises the drop limit for one refresh to accept a known
    large change accepts this one too, and that refresh becomes the next
    baseline. The error (``ShortContactList``) carries counts only.
    """
    if previous_missing is None or maximum_drop_percent > DEFAULT_MAXIMUM_DROP_PERCENT:
        return
    missing = coverage["missing"]
    allowance = contact_missing_allowance(coverage["members"])
    if missing > previous_missing + allowance:
        raise ShortContactList(
            f"The Member contact list left out {missing} Members; "
            f"the last full refresh left out {previous_missing}.",
            coverage=(
                coverage["members"],
                coverage["contact_infos"],
                missing,
                previous_missing,
                allowance,
            ),
        )


def recorded_contact_missing(cursor):
    """The ``missing`` count a full snapshot's load recorded, or ``None``."""
    load = cursor.get("load") if type(cursor) is dict else None
    coverage = load.get(CONTACT_COVERAGE_KEY) if type(load) is dict else None
    missing = coverage.get("missing") if type(coverage) is dict else None
    return missing if type(missing) is int and missing >= 0 else None


def check_source_counts(
    counts,
    derived,
    *,
    previous_full_counts,
    previous_derived_counts,
    maximum_drop_percent,
):
    """Check every record and eligibility count, then refuse once with all of them.

    Before ADM-13 the check stopped at the first count that fell; now every
    count is compared first, so a refusal carries all of them (failing or
    not) for the refused attempt to record. The first failing count still
    names the refusal, as before. Returns the checks of an accepted load.
    """
    checks = count_checks(
        counts,
        previous_full_counts=previous_full_counts,
        maximum_drop_percent=maximum_drop_percent,
    )
    if _empty(counts):
        # As before ADM-13, an empty load is refused before the eligibility
        # baseline is examined. Loads pass derived_baseline()'s result,
        # which is always usable or None; the check is defensive, so a
        # malformed baseline can never turn an empty refusal into another
        # error.
        usable = previous_derived_counts is None or valid_derived_counts(
            previous_derived_counts
        )
        refuse_drops(
            checks
            + (
                derived_checks(
                    derived,
                    baseline_counts=previous_derived_counts,
                    maximum_drop_percent=maximum_drop_percent,
                )
                if usable
                else []
            ),
            empty=True,
        )
    checks += derived_checks(
        derived,
        baseline_counts=previous_derived_counts,
        maximum_drop_percent=maximum_drop_percent,
    )
    refuse_drops(checks)
    return checks


def load_full_source(
    client,
    *,
    window,
    as_of,
    previous_full_counts=None,
    previous_derived_counts=None,
    maximum_drop_percent=DEFAULT_MAXIMUM_DROP_PERCENT,
    previous_contact_missing=None,
    progress=None,
    accept=None,
):
    """Fetch, normalize and validate without SQL or a mutable source pointer.

    The worker begins its manifest before this call, so its durable next delta
    watermark describes the start of network observation, never the end. Its
    bounded Session owns admission/fencing before each request. Callers stage
    this result only after validation succeeds and must still check admission
    and the exact campaign window again at atomic promotion. An optional
    ``progress(collection, count)`` observer hears about each downloaded
    collection in the order ``load_progress`` expects.
    ``previous_contact_missing`` is the last promoted full refresh's count
    of Members the contact list left out (``check_member_contact_coverage``).

    ``accept(checks)``, when given, is asked only when the drop check refuses
    the load for a count that fell (never for an empty load): it returns the
    evidence of an Administrator's one-time acceptance that honors
    ``checks`` (``drop_acceptance.acceptor``), recorded in the manifest under
    ``drop_acceptance.ACCEPTANCE_KEY``, or ``None``, and the refusal stands.
    The limit itself is never raised.
    """
    if (
        not isinstance(client, CoherentParishSoftClient)
        or not isinstance(window, RefreshWindow)
        or type(as_of) is not date
    ):
        raise InvalidSourcePayload(
            "A coherent client, source window and date are required."
        )
    try:
        data = load_families_and_members(
            client,
            active_only=False,
            parishioners_only=False,
            include_deceased=True,
            retain_empty_families=True,
            load_contributions=False,
            # Stewardship never reads workgroups (the delta load leaves them
            # empty too); fetching them took about seven of fourteen minutes.
            load_workgroups=False,
            progress=progress,
        )
        client.families_without_members = _families_left_without_members(data, client)
        # Checked on the raw collections, before normalization merges each
        # Member's search-row contact fields in and hides who was left out.
        coverage = member_contact_coverage(data.members, data.member_contactinfos)
        check_member_contact_coverage(
            coverage,
            previous_missing=previous_contact_missing,
            maximum_drop_percent=maximum_drop_percent,
        )
        # Catalogs are needed by initial campaign preparation even when no
        # giving window exists yet. Shared data is frozen; its collections are not.
        data.funds.update(load_funds(client, data.organization_id))
        if progress is not None:
            progress("funds", len(data.funds))
        doubled = set()
        corpus = normalize_core(
            data, as_of=as_of, families=window.families, doubled=doubled
        )
        giving = load_giving(client, corpus=corpus, window=window, as_of=as_of)
        corpus.update(
            pledge=giving.pledges,
            contribution=giving.contributions,
            # Every in-period record no current Family holds (#2922),
            # uncapped, unlike the unlisted_giving evidence below.
            unattributed=giving.unattributed,
        )
    except (
        InvalidSourcePayload,
        SourceOrganizationMismatch,
        ShiftedSourceScan,
        SourceLoadBudgetExceeded,
    ):
        # A shifted scan (including a dangling cross-collection reference)
        # and a load that ran out of time keep their types, so the worker
        # retries them (see failures).
        raise
    except (ConfigError, KeyError, TypeError, ValueError, OverflowError) as error:
        # Ordinary shared tools retain their diagnostics. The app boundary
        # cannot persist raw upstream values embedded in a parser exception,
        # except in explicitly enabled pre-launch debug logging.
        if debug_logging_enabled():
            logging.getLogger("parishkit.stewardship.debug").debug(
                "invalid provider data", exc_info=error
            )
        raise InvalidSourcePayload(
            "The source load contains invalid provider data."
        ) from None
    counts = {kind: len(rows) for kind, rows in corpus.items()}
    derived = derived_counts(corpus)
    accepted = None
    try:
        check_source_counts(
            counts,
            derived,
            previous_full_counts=previous_full_counts,
            previous_derived_counts=previous_derived_counts,
            maximum_drop_percent=maximum_drop_percent,
        )
    except DestructiveSourceChange as refusal:
        # What the refused load counted, so the worker can record a few
        # example Families with the refusal (keys only, never logged).
        refusal.counted = counted_keys(corpus)
        # An empty load is refused at any setting, so it is never offered.
        if accept is None or refusal.loss is None or refusal.loss[0] == "empty":
            raise
        accepted = accept(refusal.checks)
        if accepted is None:
            raise
    evidence = {
        "schema": "source-load-v1",
        "window_digest": window.digest,
        "maximum_drop_percent": maximum_drop_percent,
        "anonymous_pledges": giving.anonymous_pledges,
        "anonymous_contributions": giving.anonymous_contributions,
        "requests": client.request_count,
        "response_bytes": client.response_bytes,
        "as_of_date": as_of.isoformat(),
        "giving_as_of_date": as_of.isoformat(),
        # Retained in the manifest, so later refreshes can compare with it
        # even after the snapshot's rows are compacted.
        "derived_counts": derived,
        # The next full refresh's contact list baseline (#387 M4).
        CONTACT_COVERAGE_KEY: coverage,
        # The Family group lookup this load read (#1393), which Create the
        # campaign offers and its count preview reads.
        campaign_families.GROUPS_KEY: campaign_families.group_lookup_evidence(
            data.family_groups
        ),
    }
    # The configured organization's name, for display (#1554).
    evidence.update(organization_name_evidence(client))
    # The Families rule this load applied, its digest (the drop check's
    # comparison key) and any chosen group the lookup lacks; nothing for the
    # legacy rule.
    applied = campaign_families.evidence(window.families, data.family_groups)
    if applied is not None:
        evidence[campaign_families.KEY] = applied
    # Only for a key that reaches several organizations (#1554).
    evidence.update(organization_evidence(client))
    # Only when giving was left out for a Member or Family the load does
    # not hold (#2921).
    evidence.update(unlisted_giving_evidence(giving))
    # Only when an odd gift or pledge was kept (#4166).
    evidence.update(adjusted_giving_evidence(giving))
    # Only when ParishSoft holds a membership more than once (#4157).
    evidence.update(doubled_membership_evidence(doubled, corpus["ministry"]))
    # Only for a load that read a shifted collection again (#2910).
    evidence.update(shift_reread_evidence(client))
    if accepted is not None:
        from .drop_acceptance import ACCEPTANCE_KEY

        evidence[ACCEPTANCE_KEY] = accepted
    return SourceLoad(corpus, counts, evidence)
