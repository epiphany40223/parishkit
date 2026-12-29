"""Bounded, selected-period giving reads with exact Family-level source records.

Pledge list date-filter semantics are not specified by the provider. Read only
the selected funds under the coherent client's finite limits, then select by
the pledge's effective start date. A pledge recorded in November for January
must not disappear because its creation date precedes the financial period.
No out-of-period detail is returned for staging or written to an HTTP cache.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import UUID

from parishkit.parishsoft_pagination import ShiftedSourceScan
from parishkit.parishsoft_source import CoherentParishSoftClient
from parishkit.stewardship.campaigns.intervals import financial_period_end

from .canonical import (
    GivingOwnersDisagree,
    InvalidSourcePayload,
    InvalidSourceRecord,
    SourceReferenceSkew,
    valid_refused_record,
)
from .corpus import _date, _id, _put
from .windows import GivingPeriod, RefreshWindow

# What ``_family`` answers for an in-period record whose Member or Family the
# load does not hold, under a key that reaches one organization (#2921). Never
# a Family key: such a record is left out of the totals, like anonymous
# giving, and described in the load's evidence (``_unlisted``).
UNLISTED = object()
# The longest fund name an unlisted record's description keeps.
FUND_NAME_LIMIT = 200
# Each giving kind's collection name, as a shifted read logs it (#2911).
COLLECTIONS = {"pledge": "pledges", "contribution": "contributions"}
# Each giving kind's effective date, in ParishSoft's spelling.
DATE_FIELDS = {"pledge": "pledgeStartDate", "contribution": "contributionDate"}
# How the load treated a record that ParishSoft holds in an odd form and that
# it keeps anyway (#4166): one naming a Family and a Member of another Family
# (``_member_elsewhere``), by kind, and a pledge rounded to the cent.
ADJUSTMENTS = (
    "member_elsewhere_pledge",
    "member_elsewhere_contribution",
    "rounded_pledge",
)
# A load is refused when more than DISAGREEING_LIMIT records, and more than one
# in DISAGREEING_SHARE of those naming both a listed Family and a listed Member,
# name a Member of another Family. A moved Member is an exception. As the rule,
# ParishSoft has most likely filled the Family field with the parish-local
# number, which can equal another Family's DUID: money would silently go to the
# wrong households. The count keeps a small parish's few moved Members from
# stopping its refreshes; the share does the same for a large parish's many.
DISAGREEING_LIMIT = 20
DISAGREEING_SHARE = 4


class _AnswerFault(InvalidSourcePayload):
    """ParishSoft's answer doesn't fit the question it was asked (#4166).

    The record it was noticed on may be right, so it isn't named as one to
    correct (``_naming``).
    """


@dataclass(frozen=True)
class GivingResult:
    """Exact selected collections plus evidence of the records left out.

    ``anonymous_*`` count records that name no Family or Member.
    ``unlisted_*`` describe, sorted by record id, the in-period records that
    name a Member or Family the load does not hold, left out of the totals
    under a key that reaches one organization (#2921); empty otherwise.
    Each is ``_unlisted``'s description.

    ``unattributed`` holds every one of those anonymous and unlisted
    records, uncapped, as the ``unattributed`` source collection stages
    them (#2922): ``unattributed_key`` to ``unattributed_payload``.

    ``adjusted`` holds the sorted ParishSoft record ids of the in-period
    records kept although odd, by ``ADJUSTMENTS`` word; a word without any is
    absent (#4166).
    """

    pledges: dict
    contributions: dict
    anonymous_pledges: int
    anonymous_contributions: int
    unlisted_pledges: tuple = ()
    unlisted_contributions: tuple = ()
    unattributed: dict = field(default_factory=dict)
    adjusted: dict = field(default_factory=dict)


def unattributed_key(kind, identifier):
    """An unattributed record's source key: its kind and ParishSoft record id.

    Pledge and contribution ids are separate ParishSoft sequences, so the
    kind keeps them apart in the one collection.
    """
    return f"{kind}:{identifier}"


def unattributed_payload(*, kind, fund, amount, day, reason):
    """The ``unattributed`` source payload of one record no Family holds (#2922).

    ``kind`` is "pledge" or "contribution"; ``fund`` the ParishSoft fund ID;
    ``amount`` the two-place decimal text ``_amount`` made (a pledge's current
    amount, a contribution's amount); ``day`` its effective date (a
    pledge's start date, a contribution's date); ``reason`` "anonymous" (no
    Family or Member) or "unlisted" (#2921). No Family key and no DUID.
    """
    return {
        "kind": kind,
        "fund_key": str(fund),
        "amount": amount,
        "effective_date": day.isoformat(),
        "reason": reason,
    }


def _amount(value, *, kind="contribution"):
    """The amount as two-place text, never through a binary float; signs are kept.

    A contribution must be whole cents: it is money received. A pledge is
    rounded to the cent, half up, because its annual amount can be an
    installment times a number (12 x 83.333 = 999.996), and one such pledge
    must not stop every refresh (#4166).
    """
    if type(value) not in (Decimal, int):
        raise InvalidSourcePayload("Source giving amount is not an exact number.")
    amount, limit = Decimal(value), Decimal("1e20")
    if not amount.is_finite() or abs(amount) >= limit:
        raise InvalidSourcePayload("Source giving amount is out of range.")
    try:
        cents = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise InvalidSourcePayload("Source giving amount is out of range.") from None
    if cents != amount and kind != "pledge":
        raise InvalidSourcePayload("Source giving amount has fractional cents.")
    if abs(cents) >= limit:  # rounded up to it
        raise InvalidSourcePayload("Source giving amount is out of range.")
    return format(cents if cents else Decimal("0.00"), ".2f")


@contextmanager
def _naming(row, kind, fund):
    """Name the gift or pledge that a check inside refuses as invalid (#4166).

    The error keeps its message and gains the record's kind and ParishSoft
    id, the ID of the ``fund`` that was asked for and the record's date, None
    when that is what can't be read. A row without a usable id cannot be
    named, and a fault of the whole answer is no record's; those errors pass
    as they are.
    """
    try:
        yield
    except _AnswerFault:
        raise
    except InvalidSourcePayload as error:
        if type(row) is not dict:
            raise
        try:
            day = _date(row.get(DATE_FIELDS[kind]))
        except InvalidSourcePayload:
            day = None
        identifier = row.get("pledgeID" if kind == "pledge" else "contributionID")
        record = (kind, identifier, fund, day)
        if not valid_refused_record(record):
            raise
        raise InvalidSourceRecord(str(error), record=record) from error


def _periods(window):
    """Even internal callers cannot request arbitrary or ambiguous source windows."""
    if not isinstance(window, RefreshWindow) or type(window.periods) is not tuple:
        raise InvalidSourcePayload("A validated source window is required.")
    if len(window.periods) not in (0, 2) or (
        window.periods and not isinstance(window.campaign_id, UUID)
    ):
        raise InvalidSourcePayload("Source giving requires the current campaign.")
    for period in window.periods:
        if (
            not isinstance(period, GivingPeriod)
            or type(period.start) is not date
            or type(period.end) is not date
            or period.end <= period.start
            or period.start.year == 9999
            or financial_period_end(period.start) != period.end
            or type(period.funds) is not tuple
            or not 1 <= len(period.funds) <= 1000
            or any(type(key) is not int or not 1 <= key < 2**31 for key in period.funds)
            or tuple(sorted(set(period.funds))) != period.funds
        ):
            raise InvalidSourcePayload("Source giving period or funds are invalid.")
    return window.periods


def _family(row, corpus, *, kind, identifier, tolerate_unlisted=False):
    """The record's Family key; None for anonymous giving.

    A Member or Family the load does not hold is a dangling reference
    (``SourceReferenceSkew``), unless ``tolerate_unlisted``, when it answers
    ``UNLISTED`` (#2921), except that a record naming a listed Family and an
    unlisted Member stays that Family's. A dangling reference names the gift
    (``kind`` and its ``identifier``), the record to look up in ParishSoft
    when it persists (#2911). Malformed references always fail.

    A record naming a listed Family and a listed Member of another Family is
    the named Family's: the Member may have moved since (#4166). That holds
    for a key that reaches several organizations too: the record carries its
    own organization, and ``_record`` has refused any but the configured one.
    ``load_giving`` refuses the load when such records are the rule.
    """
    family = row.get("familyID" if kind == "pledge" else "familyId")
    member = row.get("memberID" if kind == "pledge" else "memberId")
    # Explicit zero is the provider's unassigned reference, not a valid DUID.
    for owner in (family, member):
        if owner is not None and (type(owner) is not int or owner < 0):
            raise InvalidSourcePayload("Source giving ownership is invalid.")
    # Keep ParishKit's established link_family_pledges/contributions contract:
    # the giving DTO's inconsistent Id spelling denotes the Family DUID. The
    # separately retained parish-local familyID is not an alternate namespace.
    # Falling back to it can attach money to a different household.
    member_key = str(_id(member)) if member else None
    family_key = str(_id(family)) if family else None
    missing = (
        "Member"
        if member_key is not None and member_key not in corpus["member"]
        else "Family"
        if family_key is not None and family_key not in corpus["family"]
        else None
    )
    if missing is not None:
        if not tolerate_unlisted:
            raise SourceReferenceSkew(
                f"Source giving has no retained {missing}.",
                collection=COLLECTIONS[kind],
                record=(kind, identifier),
            )
        if missing == "Member" and family_key in corpus["family"]:
            # The record's own Family DUID is the household (see above); a
            # Member removed from ParishSoft must not take a listed Family's
            # gift out of its totals.
            return family_key
        return UNLISTED
    if family_key is None and member_key is not None:
        return corpus["member"][member_key]["family_key"]
    # The Family the record names, even when its Member is in another one now:
    # giving it to that one would move money between households in a past year.
    return family_key


def _member_elsewhere(row, corpus, *, kind):
    """Whether a record names a listed Family and a Member of another (#4166).

    None when it doesn't name both a listed Family and a listed Member, so
    can't say. ``_family`` has checked both references.
    """
    family = str(row.get("familyID" if kind == "pledge" else "familyId"))
    member = str(row.get("memberID" if kind == "pledge" else "memberId"))
    if family not in corpus["family"] or member not in corpus["member"]:
        return None
    return corpus["member"][member]["family_key"] not in (None, family)


def _unlisted(row, corpus, *, kind, identifier, day, fund, amount):
    """Describe a record left out for an unlisted owner (#2921).

    The ParishSoft record id, date and fund ID and the Family and Member
    DUIDs it names (None for none) are numbers and dates, which the log may
    carry. Staff cannot see record ids in ParishSoft, so the fund's name
    and, for a contribution, its amount are kept too, for the Admin page
    only, never the log.
    """
    family = row.get("familyID" if kind == "pledge" else "familyId")
    member = row.get("memberID" if kind == "pledge" else "memberId")
    name = corpus["fund"][str(fund)].get("name")
    record = {
        "id": identifier,
        "date": day.isoformat(),
        "fund": fund,
        "fund_name": name[:FUND_NAME_LIMIT] if type(name) is str and name else None,
        "family": family or None,
        "member": member or None,
    }
    if kind == "contribution":
        record["amount"] = amount
    return record


def _record(row, *, kind, fund, organization_id):
    """Require identity, tenant and a usable date before deciding period scope.

    A record of another organization or fund than the one asked for, or that
    doesn't say, is ParishSoft's fault and not the record's (``_AnswerFault``).
    """
    if type(row) is not dict:
        raise InvalidSourcePayload("Source giving entry is not a record.")
    identifier = _id(row.get("pledgeID" if kind == "pledge" else "contributionID"))
    org_field, fund_field = (
        ("organizationID", "fundID")
        if kind == "pledge"
        else ("organizationId", "fundId")
    )
    for name, asked in ((org_field, organization_id), (fund_field, fund)):
        # The type too: True equals 1.
        if type(row.get(name)) is not int or row[name] != asked:
            raise _AnswerFault("Source giving does not match its tenant/fund query.")
    day = _date(row.get(DATE_FIELDS[kind]))
    if day is None:
        raise InvalidSourcePayload("Source giving effective date is unavailable.")
    return identifier, date.fromisoformat(day)


def load_giving(client, *, corpus, window, as_of):
    """Return only complete, exact current/comparison-period Family giving.

    Pledges are kept for both periods. Contributions are asked for the
    comparison period only (#4211): nothing counts a gift of the commitment
    period, so an odd one must not stop a refresh.

    Every read uses the coherent client's page/budget checks and owning bounded
    Session. No financial window means no detail reads. A missing selected fund,
    unsupported response or ambiguous in-scope ownership fails the entire load;
    callers must not convert failure into a verified zero aggregate.

    An in-period record naming a Member or Family the load does not hold
    fails the load as a dangling reference when the key reaches several
    organizations, since it could be another parish's (#1554). Under a key
    that reaches only the configured organization it is almost always a
    record ParishSoft keeps for a Family it no longer lists (one that left
    the parish, or was merged), which no retry changes. It is still parish
    income, so like anonymous giving it is attached to no Family and
    described instead (#2921). A Family created between the Family read and
    the giving read is then left out for one refresh and attached on the
    next. Every anonymous or unlisted in-period record is also returned in
    ``unattributed`` for the parish-wide totals (#2922).

    Two odd records are kept instead of stopping every refresh, and listed in
    ``adjusted`` (#4166): one whose Member is in another Family than the one it
    names (``_family``), and a pledge with fractions of a cent (``_amount``).
    A record that is still refused is named by the error (``_naming``). When
    records of the first kind are the rule and not the exception, over all
    funds and both kinds, the whole load is refused (``DISAGREEING_LIMIT``).
    """
    if not isinstance(client, CoherentParishSoftClient) or type(as_of) is not date:
        raise InvalidSourcePayload("Giving requires a coherent source client and date.")
    client._guard()
    periods = _periods(window)
    scopes = {
        "pledge": periods,
        "contribution": (window.comparison,) if periods else (),
    }
    funds = sorted({fund for period in periods for fund in period.funds})
    if any(str(fund) not in corpus["fund"] for fund in funds):
        raise InvalidSourcePayload("A selected source giving fund is unavailable.")
    result = {"pledge": {}, "contribution": {}}
    anonymous = {"pledge": set(), "contribution": set()}
    unlisted = {"pledge": {}, "contribution": {}}
    unattributed = {}
    adjusted = {name: [] for name in ADJUSTMENTS}
    comparable = 0  # records naming both a listed Family and a listed Member
    tolerate = client.organizations_reached == 1
    seen = {"pledge": set(), "contribution": set()}
    for fund in funds:
        for kind in ("pledge", "contribution"):
            selected = [period for period in scopes[kind] if fund in period.funds]
            queries = (
                [None]
                if kind == "pledge"
                else [
                    (period.start, min(period.end, as_of))
                    for period in selected
                    if period.start <= as_of
                ]
            )
            for interval in queries:
                parameters = {
                    "OrganizationID"
                    if kind == "pledge"
                    else "OrganizationId": client.expected_organization_id,
                    "FundID" if kind == "pledge" else "FundId": fund,
                }
                if interval is not None:
                    parameters.update(
                        StartDate=interval[0].isoformat(),
                        EndDate=interval[1].isoformat(),
                    )
                endpoint = (
                    "offering/pledge/list"
                    if kind == "pledge"
                    else "offering/contributiondetail/list"
                )
                for row in client.get_paginated(endpoint, parameters):
                    with _naming(row, kind, fund):
                        identifier, day = _record(
                            row,
                            kind=kind,
                            fund=fund,
                            organization_id=client.expected_organization_id,
                        )
                        if interval and not interval[0] <= day <= interval[1]:
                            raise _AnswerFault(
                                "Source contribution ignores its date query."
                            )
                    matches = [
                        period
                        for period in selected
                        if period.start <= day <= period.end
                    ]
                    if not matches:
                        continue
                    # Out-of-period pledge history is neither stored nor totaled.
                    # Its money/household fields need not satisfy current-period
                    # validation. An unknown date cannot prove exclusion and
                    # still fails closed in _record above.
                    given = row.get(
                        "currentPledgeAmount"
                        if kind == "pledge"
                        else "contributionAmount"
                    )
                    with _naming(row, kind, fund):
                        amount = _amount(given, kind=kind)
                        family = _family(
                            row,
                            corpus,
                            kind=kind,
                            identifier=identifier,
                            tolerate_unlisted=tolerate,
                        )
                    payload = {
                        "family_key": family,
                        "fund_key": str(fund),
                        "amount": amount,
                        "effective_date": day.isoformat(),
                    }
                    if identifier in seen[kind]:
                        # One query never returns a record twice, so this one
                        # moved to another fund between two funds' queries,
                        # minutes apart (#387): a shifted scan, retried, not
                        # invalid data.
                        raise ShiftedSourceScan(
                            "Source giving changed during the load.",
                            check="giving_changed",
                            collection=COLLECTIONS[kind],
                        )
                    seen[kind].add(identifier)
                    elsewhere = _member_elsewhere(row, corpus, kind=kind)
                    comparable += elsewhere is not None
                    if elsewhere:
                        adjusted[f"member_elsewhere_{kind}"].append(identifier)
                    if Decimal(amount) != given:  # only a pledge is rounded
                        adjusted["rounded_pledge"].append(identifier)
                    if family is None:
                        anonymous[kind].add(identifier)
                    elif family is UNLISTED:
                        unlisted[kind][identifier] = _unlisted(
                            row,
                            corpus,
                            kind=kind,
                            identifier=identifier,
                            day=day,
                            fund=fund,
                            amount=amount,
                        )
                    else:
                        _put(result, kind, str(identifier), payload)
                        continue
                    # Parish income no current Family holds (#2922): kept
                    # whole for the parish-wide totals, never as a Family's.
                    unattributed[unattributed_key(kind, identifier)] = (
                        unattributed_payload(
                            kind=kind,
                            fund=fund,
                            amount=amount,
                            day=day,
                            reason="anonymous" if family is None else "unlisted",
                        )
                    )
    disagreeing = sum(len(adjusted[f"member_elsewhere_{kind}"]) for kind in COLLECTIONS)
    if disagreeing > DISAGREEING_LIMIT and disagreeing * DISAGREEING_SHARE > comparable:
        raise GivingOwnersDisagree(
            "Source giving names Members of other Families too often.",
            disagreement=(disagreeing, comparable),
        )
    return GivingResult(
        result["pledge"],
        result["contribution"],
        len(anonymous["pledge"]),
        len(anonymous["contribution"]),
        tuple(record for _, record in sorted(unlisted["pledge"].items())),
        tuple(record for _, record in sorted(unlisted["contribution"].items())),
        unattributed,
        {name: tuple(sorted(ids)) for name, ids in adjusted.items() if ids},
    )
