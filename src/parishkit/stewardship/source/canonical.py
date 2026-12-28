"""Deterministic, bounded source payloads with no lossy numeric conversions.

Adapters normalize their field semantics first. Dates are ISO strings and money
is an exact decimal string, never a binary float. Mapping order is irrelevant;
array order is meaningful and must be normalized by the collection's adapter.
No input value is included in a validation error.
"""

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal

from parishkit.parishsoft_pagination import ShiftedSourceScan


class InvalidSourcePayload(ValueError):
    """A source payload cannot participate in a validated coherent snapshot."""


# Which ParishSoft record a dangling reference (#2911) or a refused gift or
# pledge (#4166) names, as the closed kind of the numeric source ID logged with
# it, so an operator can look the record up in ParishSoft and correct it.
# Never a name.
RECORD_KINDS = frozenset(
    {
        # A gift's own ID (contributionID, pledgeID) whose Family or Member
        # ParishSoft's lists do not include.
        "contribution",
        "pledge",
        # A Member's DUID whose Family the Families list does not include.
        "member",
        # A roster's Ministry ID that the Ministry list does not include.
        "ministry",
        # A roster entry's Member DUID that the Members list does not include.
        "roster_member",
        # A reminder WorkGroup's Family DUID that the Families list does not
        # include.
        "workgroup_family",
    }
)


def valid_record(value):
    """Whether ``value`` names one record: (a ``RECORD_KINDS`` word, its ID)."""
    return (
        type(value) is tuple
        and len(value) == 2
        and type(value[0]) is str
        and value[0] in RECORD_KINDS
        and type(value[1]) is int
        and 1 <= value[1] < 2**63
    )


def valid_refused_record(value):
    """Whether ``value`` describes one refused gift or pledge (#4166).

    (kind, ID, fund ID, date): the first two are a ``valid_record``; the date
    is ISO text, or None when ParishSoft's can't be read.
    """
    if type(value) is not tuple or len(value) != 4 or not valid_record(value[:2]):
        return False
    fund, day = value[2:]
    if type(fund) is not int or not 1 <= fund < 2**31:
        return False
    if day is None:
        return True
    try:
        return type(day) is str and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


class InvalidSourceRecord(InvalidSourcePayload):
    """One gift or pledge is refused as invalid data (#4166).

    Handled as every ``InvalidSourcePayload``; ``record`` describes the record
    to correct in ParishSoft, for the worker's log (``valid_refused_record``).
    ParishSoft doesn't show staff its ID, so the fund and the date are what
    they find it by.
    """

    def __init__(self, message, *, record):
        """Keep the record's description beside the fixed message."""
        if not valid_refused_record(record):
            raise ValueError("A refused record must be a kind, ID, fund and date.")
        super().__init__(message)
        self.record = record


def valid_disagreement(value):
    """Whether ``value`` is (disagreeing records, of how many): 1 <= n <= of."""
    return (
        type(value) is tuple
        and len(value) == 2
        and all(type(number) is int for number in value)
        and 1 <= value[0] <= value[1]
    )


class GivingOwnersDisagree(InvalidSourcePayload):
    """Too many gifts and pledges name a Member of another Family (#4166).

    No single record is at fault, so none is named; ``disagreement`` is how
    many of how many (``valid_disagreement``), for the worker's log.
    """

    def __init__(self, message, *, disagreement):
        """Keep the two counts beside the fixed message."""
        if not valid_disagreement(disagreement):
            raise ValueError("A disagreement must be two counts.")
        super().__init__(message)
        self.disagreement = disagreement


class SourceReferenceSkew(ShiftedSourceScan):
    """One collection names a record another collection did not return.

    A full load reads Families, Members, rosters and giving one after another
    over several minutes, so a Member, enrollment or gift added in between
    can name a record the earlier read never saw (#387). That is a shifted
    scan, retried within the bounded provider-failure allowance, not invalid
    data; a reference that stays dangling on every attempt still fails then,
    and then a record in ParishSoft needs correcting (a roster entry for a
    removed Member, say, or a gift recorded to a deleted or merged Family
    under a key that reaches several organizations: with one, giving
    tolerates it, #2921). Shape and type errors stay InvalidSourcePayload.

    Its check is always ``dangling_reference``; ``collection`` names the
    collection holding the reference, and ``record`` the record to look up,
    as (kind, numeric source ID) with kind one of ``RECORD_KINDS`` (#2911).
    """

    def __init__(self, message, *, collection=None, record=None):
        """Name the check every reference skew fails, the referring list and
        the record to correct."""
        if record is not None and not valid_record(record):
            raise ValueError("A dangling reference's record must be a kind and ID.")
        super().__init__(message, check="dangling_reference", collection=collection)
        self.record = record


def _normalize(value, depth=0):
    """Accept only bounded JSON data and explicit lossless domain scalar types."""
    if depth > 16:
        raise InvalidSourcePayload("Source payload nesting exceeds its bound.")
    if value is None or type(value) in (bool, int):
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise InvalidSourcePayload("Source integer exceeds its supported range.")
        return value
    if type(value) is str:
        if "\0" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise InvalidSourcePayload("Source text contains unsupported characters.")
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise InvalidSourcePayload(
                "Source timestamps require an explicit timezone."
            )
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        if (
            not value.is_finite()
            or abs(value) >= Decimal("1e20")
            or abs(value.as_tuple().exponent) > 30
        ):
            raise InvalidSourcePayload(
                "Source amount is not finite or is out of range."
            )
        text = format(value, "f")
        return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"
    if type(value) is dict:
        if len(value) > 10000 or any(type(key) is not str for key in value):
            raise InvalidSourcePayload("Source mappings require bounded string keys.")
        return {
            _normalize(key, depth + 1): _normalize(item, depth + 1)
            for key, item in value.items()
        }
    if type(value) is list:
        if len(value) > 10000:
            raise InvalidSourcePayload("Source array exceeds its bound.")
        return [_normalize(item, depth + 1) for item in value]
    raise InvalidSourcePayload("Source payload contains an unsupported value type.")


def canonical_payload(payload):
    """Return canonical UTF-8 JSON text and its mandatory SHA-256 content digest."""
    if type(payload) is not dict:
        raise InvalidSourcePayload("Source entity payload must be a mapping.")
    text = json.dumps(
        _normalize(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    encoded = text.encode("utf-8")
    if len(encoded) > 1024 * 1024:
        raise InvalidSourcePayload("Source entity payload exceeds its byte limit.")
    return text, hashlib.sha256(encoded).hexdigest()
