"""Parish-wide totals of the giving no current Family holds (#2922).

A full load stores every in-period pledge and contribution that no current
Family holds as the snapshot's ``unattributed`` collection: anonymous giving
(no Family or Member) and giving that names a Family or Member ParishSoft no
longer lists (#2921). Each parish-wide figure of ParishSoft giving shows it
on one line of its own, "Not attached to a current Family", never added into
the figure, with its breakdown (anonymous, or from a Family no longer
listed) in the line's detail (data spec, "Giving attached to no current
Family").

This module is that line's read model, with no presentation: for one
snapshot and one giving period it totals each kind (pledges and
contributions) overall and per fund, with the anonymous and no-longer-listed
amounts and record counts. ``summarize`` is the pure arithmetic;
``read_unattributed_giving`` reads one promoted snapshot's records under a
share lock, so compaction cannot remove them mid-read. A snapshot promoted
before the collection existed (migration 0223), or one that does not hold
every record its counts promise, is unavailable, never zero. Callers still
check the snapshot's giving observation against the campaign's window
(``responses.financial_inputs.giving_observation``) exactly as for the
Family figure beside the line, which the line follows.
"""

import json
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from django.db import connection, transaction

from parishkit.stewardship.source.version_models import (
    UNATTRIBUTED_KINDS,
    UNATTRIBUTED_REASONS,
)
from parishkit.stewardship.source.windows import GivingPeriod

from .money import MoneyAmount, source_cents

# The snapshot count key of the collection (source.corpus.KINDS).
COLLECTION = "unattributed"


@dataclass(frozen=True)
class UnattributedTotal:
    """One total of unattributed giving and why no Family holds it.

    ``cents`` and ``records`` map each reason ("anonymous", "unlisted") to
    its signed total in cents and its number of records.
    """

    cents: dict
    records: dict

    @property
    def anonymous(self):
        """The anonymous giving: it names no Family or Member."""
        return MoneyAmount(self.cents["anonymous"])

    @property
    def unlisted(self):
        """The giving from a Family (or Member) ParishSoft no longer lists."""
        return MoneyAmount(self.cents["unlisted"])

    @property
    def total(self):
        """The line's own amount: both reasons together."""
        return MoneyAmount(sum(self.cents.values()))

    @property
    def record_count(self):
        """How many records the total adds up."""
        return sum(self.records.values())


@dataclass(frozen=True)
class UnattributedKind:
    """One kind's unattributed totals: overall and per fund.

    ``funds`` maps the string key of every fund in the period, in the
    period's order, to its total; a fund with no such giving totals zero.
    """

    overall: UnattributedTotal
    funds: dict


@dataclass(frozen=True)
class UnattributedGiving:
    """One snapshot's unattributed totals for one period, per kind."""

    snapshot_id: UUID | None
    pledge: UnattributedKind
    contribution: UnattributedKind


class _Sum:
    """A running total per reason (cents and records) for one fund or overall."""

    def __init__(self):
        """Start at zero for each reason."""
        self.cents = dict.fromkeys(UNATTRIBUTED_REASONS, 0)
        self.records = dict.fromkeys(UNATTRIBUTED_REASONS, 0)

    def add(self, reason, cents):
        """Count one record."""
        self.cents[reason] += cents
        self.records[reason] += 1

    def frozen(self):
        """The immutable total."""
        return UnattributedTotal(dict(self.cents), dict(self.records))


def _record(payload):
    """``(kind, fund key, day, reason, cents)`` of one stored payload.

    Raises ValueError for anything but the exact shape the load stores
    (``source.giving.unattributed_payload``), so a malformed record makes
    the totals unavailable rather than quietly smaller.
    """
    if type(payload) is not dict or set(payload) != {
        "kind",
        "fund_key",
        "amount",
        "effective_date",
        "reason",
    }:
        raise ValueError("Unattributed giving has an unknown shape.")
    kind, fund, reason = payload["kind"], payload["fund_key"], payload["reason"]
    if (
        kind not in UNATTRIBUTED_KINDS
        or reason not in UNATTRIBUTED_REASONS
        or type(fund) is not str
        or not fund.isascii()
        or not fund.isdecimal()
        or str(int(fund)) != fund
        or not 0 < int(fund) < 2**31
        or type(payload["effective_date"]) is not str
    ):
        raise ValueError("Unattributed giving is malformed.")
    day = date.fromisoformat(payload["effective_date"])
    if day.isoformat() != payload["effective_date"]:
        raise ValueError("Unattributed giving has a malformed date.")
    return kind, fund, day, reason, source_cents(payload["amount"])


def summarize(payloads, period, *, through=None, snapshot_id=None):
    """Total ``payloads`` (stored ``unattributed`` payloads) for one period.

    ``period`` is a ``source.windows.GivingPeriod``: its funds, and its
    inclusive start and end dates, which a record's effective date (a
    pledge's start date, a contribution's date) must fall in, as for the
    Family giving beside the line. ``through``, when given, also ends the
    contribution period at that day (the snapshot's giving date), as
    contributions after it were never read; pledges are not cut off.
    Records outside the period or its funds are left out. Raises
    ValueError for a malformed record.
    """
    if not isinstance(period, GivingPeriod):
        raise TypeError("A trusted giving period is required.")
    if through is not None and type(through) is not date:
        raise TypeError("The contribution cutoff must be a date.")
    funds = [str(fund) for fund in period.funds]
    sums = {
        kind: {"overall": _Sum(), "funds": {fund: _Sum() for fund in funds}}
        for kind in UNATTRIBUTED_KINDS
    }
    for payload in payloads:
        kind, fund, day, reason, cents = _record(payload)
        end = period.end
        if kind == "contribution" and through is not None:
            end = min(end, through)
        if fund not in sums[kind]["funds"] or not period.start <= day <= end:
            continue
        sums[kind]["overall"].add(reason, cents)
        sums[kind]["funds"][fund].add(reason, cents)
    kinds = {
        kind: UnattributedKind(
            entry["overall"].frozen(),
            {fund: total.frozen() for fund, total in entry["funds"].items()},
        )
        for kind, entry in sums.items()
    }
    return UnattributedGiving(snapshot_id, kinds["pledge"], kinds["contribution"])


def read_unattributed_giving(period, *, through=None, snapshot_id=None):
    """One promoted snapshot's unattributed totals for ``period``, or None.

    ``snapshot_id`` names the snapshot (a report's pinned source); None
    reads the current one. ``period`` and ``through`` are ``summarize``'s.
    None when there is no such snapshot, it is not promoted or has been
    compacted, it was promoted before the collection existed (its counts
    have no ``unattributed``), it holds a different number of records than
    its counts promise, or a record is malformed: an unavailable total,
    never zero. The snapshot row is share-locked through the read, as
    ``source.snapshots.read_snapshot`` does, so compaction cannot remove
    the records meanwhile. Two queries (three to find the current
    snapshot), reading only columns the web and worker logins may read.
    """
    from parishkit.stewardship.source.snapshot_models import SourceCurrent
    from parishkit.stewardship.source.version_models import SnapshotUnattributed

    if not isinstance(period, GivingPeriod):
        raise TypeError("A trusted giving period is required.")
    if through is not None and type(through) is not date:
        raise TypeError("The contribution cutoff must be a date.")
    with transaction.atomic():
        if snapshot_id is None:
            snapshot_id = SourceCurrent.objects.values_list(
                "snapshot_id", flat=True
            ).first()
            if snapshot_id is None:
                return None
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT counts FROM stewardship_source_snapshot WHERE id=%s "
                "AND state='promoted' AND compacted_at IS NULL FOR SHARE",
                [snapshot_id],
            )
            row = cursor.fetchone()
        if row is None:
            return None
        counts = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        expected = counts.get(COLLECTION) if type(counts) is dict else None
        if type(expected) is not int or expected < 0:
            return None
        canonical = list(
            SnapshotUnattributed.objects.filter(snapshot_id=snapshot_id).values_list(
                "payload__canonical", flat=True
            )
        )
    if len(canonical) != expected:
        return None
    try:
        return summarize(
            (json.loads(text) for text in canonical),
            period,
            through=through,
            snapshot_id=snapshot_id,
        )
    except (ValueError, OverflowError):
        return None
