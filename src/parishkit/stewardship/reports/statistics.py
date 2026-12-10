"""Exact current-population statistics over detached, reproducible observations.

The capture owner supplies one coherent source/configuration/submission/refusal
observation. Calculations perform no database or clock I/O. Private minimal
source projections are canonical text, not shallowly frozen mutable dictionaries;
each decode returns a fresh document. BG-07 must retain observations and source
protection under its own durable digest owner before using them asynchronously.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from parishkit.stewardship.campaigns.domain import Money, Percentage
from parishkit.stewardship.responses.financial_inputs import (
    FinancialDefinition,
    GivingObservation,
    financial_definition,
    giving_observation,
)
from parishkit.stewardship.source.families import FamilySuppressions, family_recipients
from parishkit.stewardship.web.presentation import out_of

from .money import MoneyAmount, source_cents
from .unattributed_giving import COLLECTION, UnattributedTotal, summarize


class StatisticsUnavailable(ValueError):
    """Invalid/incomplete observations never disclose their private input values."""


def _instant(value):
    """Require an aware serialized instant and normalize it to UTC."""
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError
    return result.astimezone(UTC)


@dataclass(frozen=True)
class StatisticsInputs:
    """An internal private document, not a public export or authorization token."""

    canonical: str = field(repr=False)

    @classmethod
    def capture(cls, document):
        """Detach the caller's mutable values without retaining their references."""
        return cls(json.dumps(document, sort_keys=True, separators=(",", ":")))

    def document(self):
        """Return a fresh copy for an authorized durable owner or recalculation."""
        return json.loads(self.canonical)


@dataclass(frozen=True)
class PopulationStatistics:
    """One population's counts and its exact annual pledges.

    The population is the current campaign Families (``CampaignStatistics.
    active``) or the historical cohort (``cohort``). A cohort Family no
    longer in the ParishSoft data has no Members, email or reach to count,
    so those figures count only the Families still in that data.
    """

    families: int
    active_members: int
    eligible_email: int
    deliverable_email: int
    responses: int
    annual_pledge: MoneyAmount

    @property
    def no_deliverable_email(self):
        """The postal/outreach complement uses exactly the same Family base."""
        return self.families - self.deliverable_email

    def proportion(self, name):
        """Reuse the application's exact US count/percentage presentation."""
        if name not in {"eligible_email", "deliverable_email", "responses"}:
            raise ValueError("Unknown statistics proportion.")
        return out_of(Percentage(getattr(self, name), self.families))


@dataclass(frozen=True)
class CampaignStatistics:
    """Aggregate results retain their full source and observation provenance."""

    campaign_id: UUID
    configuration_id: UUID
    observed_at: datetime
    source_id: UUID | None
    source_generation: int | None
    source_as_of: datetime | None
    submission_watermark: int
    active: PopulationStatistics | None
    financial_enabled: bool
    financial: FinancialDefinition | None
    giving: GivingObservation | None
    # Every snapshot pledge in the comparison funds and period, whatever each
    # Family's status (#728). It is the only comparison figure, captured as
    # one aggregate: no Family's own comparison pledges leave the database.
    comparison_pledge_all: MoneyAmount = MoneyAmount(None)
    # The line beside it (#2922): the pledges in the same funds and period
    # that no current Family holds (anonymous, or naming a Family or Member
    # the snapshot's data does not list), totalled by
    # ``unattributed_giving.summarize`` with its breakdown. None
    # (unavailable, never zero) whenever ``comparison_pledge_all`` is, and
    # for a snapshot that does not hold every such record (one promoted
    # before migration 0223 holds none).
    comparison_unattributed: UnattributedTotal | None = None
    # The historical cohort's figures (every Family ever eligible in the
    # campaign, #2324), from the same capture as ``active``; None without
    # a source, as ``active`` is.
    cohort: PopulationStatistics | None = None
    # The DUIDs of each population, by scope ("current" and "historical"),
    # so a page can count other rows (the response funnel's) over exactly
    # these Families. Internal only: no page or export shows them.
    duids: dict = field(default_factory=dict, repr=False, compare=False)

    def population(self, scope):
        """The figures of ``scope``: "current" (``active``) or "historical"."""
        if scope not in ("current", "historical"):
            raise ValueError("Unknown population scope.")
        return self.active if scope == "current" else self.cohort


def _comparison_unattributed(source, financial, comparison_all):
    """The comparison pledges no current Family holds, or None (#2922).

    The capture detaches every such pledge in the comparison funds (no
    Family key or DUID is in them) with the snapshot's own count of its
    ``unattributed`` records. The total counts only when the figure beside
    it does and the snapshot holds every record its counts promise: a
    snapshot promoted before migration 0223 has no such count, and a
    capture made before #2922 carries no records, so both stay
    unavailable, never zero. ``summarize`` applies the comparison period's
    dates and funds again. A malformed record, or a total or breakdown
    amount beyond ``Money``'s bound (which the page and export could not
    format), makes the line (only) unavailable.
    """
    count = source.get("unattributed_count")
    expected = source["counts"].get(COLLECTION)
    payloads = source.get("comparison_unattributed")
    if (
        not comparison_all.available
        or type(count) is not int
        or type(expected) is not int
        or count != expected
        or type(payloads) is not list
    ):
        return None
    try:
        total = summarize(payloads, financial.comparison).pledge.overall
        # Money refuses (ValueError) an amount beyond its bound. The tile
        # formats the total and both details, and signed parts can each
        # exceed the bound while the total does not, so all three count.
        for amount in (total.total, total.anonymous, total.unlisted):
            Money(amount.cents)
        return total
    except (ValueError, OverflowError):
        # Only this line goes unavailable: the other figures stay.
        return None


def _calculate(document):
    """Validate the exact envelope, then group source/response inputs only once."""
    if document["schema"] != "campaign-statistics-v1":
        raise ValueError
    campaign_id = UUID(document["campaign_id"])
    configuration_id = UUID(document["configuration_id"])
    observed_at = _instant(document["observed_at"])
    watermark = document["submission_watermark"]
    if type(watermark) is not int or not 0 <= watermark < 2**63:
        raise ValueError
    configuration = document["configuration"]
    financial_enabled = "financial" in configuration["modules"]
    financial = (
        financial_definition(configuration, campaign_id=campaign_id)
        if financial_enabled and configuration["financial"] is not None
        else None
    )
    metadata = dict(
        campaign_id=campaign_id,
        configuration_id=configuration_id,
        observed_at=observed_at,
        submission_watermark=watermark,
        financial_enabled=financial_enabled,
        financial=financial,
    )
    source = document["source"]
    if source is None:
        return CampaignStatistics(
            **metadata,
            source_id=None,
            source_generation=None,
            source_as_of=None,
            active=None,
            giving=None,
        )
    source_id = UUID(source["id"])
    generation = source["generation"]
    source_as_of = _instant(source["promoted_at"])
    if (
        type(generation) is not int
        or not 0 < generation < 2**63
        or source_as_of > observed_at
    ):
        raise ValueError
    corpus = document["corpus"]
    for kind in ("family", "member"):
        if len(corpus[kind]) != source["counts"][kind]:
            raise ValueError
    recipients = family_recipients(
        corpus,
        suppressed_addresses=FamilySuppressions(
            frozenset((row[0], row[1]) for row in document["refusals"])
        ),
    )
    active = {row.status.duid for row in recipients if row.status.portal_eligible}
    eligible = {row.status.duid for row in recipients if row.status.email_eligible}
    deliverable = {
        row.status.duid for row in recipients if row.status.email_deliverable
    }
    members = Counter()
    for member in corpus["member"].values():
        if (
            type(member["active"]) is not bool
            or member["family_key"] not in corpus["family"]
        ):
            raise ValueError
        if member["active"]:
            members[int(member["family_key"])] += 1
    cohort = set(document["ever_eligible"])
    if any(type(duid) is not int or not 0 < duid < 2**31 for duid in cohort):
        raise ValueError
    responses = {}
    sequences = set()
    for row in document["responses"]:
        duid, sequence, amount = row
        if (
            duid not in cohort
            or duid in responses
            or type(sequence) is not int
            or not 0 < sequence <= watermark
            or sequence in sequences
        ):
            raise ValueError
        value = MoneyAmount(source_cents(amount) if amount is not None else None)
        if value.available and not 0 <= value.cents <= 99_999_999_999:
            raise ValueError
        sequences.add(sequence)
        responses[duid] = value
    giving = giving_observation(source["cursor"], financial) if financial else None
    # The aggregate counts only when the snapshot holds every pledge row it
    # promised: an incomplete set would show a low total, not Unavailable.
    # The count is a plain number; no Family's own pledges are detached.
    count = source.get("pledge_count")
    complete = type(count) is int and count == source["counts"]["pledge"]
    # Observations retained before #728 (daily digest snapshots) lack the
    # all-Families aggregate: it stays unavailable there, never zero. Their
    # per-Family "pledges" rows are ignored; nothing reads them any more.
    everyone = source.get("comparison_pledge_all")
    comparison_all = MoneyAmount(
        source_cents(everyone)
        if giving is not None and complete and everyone is not None
        else None
    )
    unattributed = _comparison_unattributed(source, financial, comparison_all)

    def population(identities):
        """Sum exact annual answers, never installment displays or Test versions."""
        responders = identities & responses.keys()
        amounts = [responses[duid] for duid in responders]
        annual = MoneyAmount(
            sum(amount.cents for amount in amounts)
            if financial and all(amount.available for amount in amounts)
            else None
        )
        return PopulationStatistics(
            len(identities),
            sum(members[duid] for duid in identities),
            len(identities & eligible),
            len(identities & deliverable),
            len(responders),
            annual,
        )

    return CampaignStatistics(
        **metadata,
        source_id=source_id,
        source_generation=generation,
        source_as_of=source_as_of,
        active=population(active),
        giving=giving,
        comparison_pledge_all=comparison_all,
        comparison_unattributed=unattributed,
        cohort=population(cohort),
        duids={"current": frozenset(active), "historical": frozenset(cohort)},
    )


def calculate_statistics(inputs):
    """Reproduce aggregates from frozen inputs; missing source remains unavailable."""
    if not isinstance(inputs, StatisticsInputs):
        raise TypeError("Statistics require trusted inputs.")
    try:
        return _calculate(inputs.document())
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        raise StatisticsUnavailable("Campaign statistics are unavailable.") from None
