"""Synthetic complete household values shared by pure, HTTP and browser tests."""

from datetime import UTC, datetime

from parishkit.stewardship.responses.census import HOUSEHOLD_FIELDS, blank_address
from parishkit.stewardship.responses.member_census import MEMBER_FIELDS
from parishkit.stewardship.responses.merge import KnownValue


def member(**changes):
    """Complete synthetic browser fields, including explicit required choices."""
    return {field.name: "" for field in MEMBER_FIELDS} | {
        "first_name": "Alex",
        "last_name": "Sample",
        "birth_date": "1960-01-01",
        "gender": "Unspecified",
        "language": "English",
        **changes,
    }


def address(**changes):
    """An invented mailing address, never a claim of an actual deliverable location."""
    return {
        "line1": "123 Sample Street",
        "line2": "",
        "city": "Louisville",
        "region": "KY",
        "postal_code": "40223",
        "country": "US",
        **changes,
    }


def household(**changes):
    """An untouched browser answer represents every currently unavailable field."""
    return {
        "home_address": blank_address(),
        "email_opt_out": None,
        **changes,
    }


def sources(**changes):
    """Only the trusted source owner supplies availability, never the browser."""
    return {field: KnownValue(False) for field in HOUSEHOLD_FIELDS} | changes


SUBMITTED = datetime(2054, 10, 5, 14, 30, tzinfo=UTC)


def row(**values):
    """One proposal row as the query returns it, with overrides.

    A Family's is one ParishSoft's value of was not read, unless given.
    """
    unread = {
        f"{name}_{part}": empty
        for name in ("baseline", "current")
        for part, empty in (("available", False), ("value", None))
    }
    return {
        "id": "1",
        "entity_kind": "member",
        "entity_key": "41",
        "field": "mobile_phone",
        "baseline_available": True,
        "baseline_value": "555-0100",
        "submitted_value": "555-0199",
        "current_available": True,
        "current_value": "555-0100",
        "admin_value_set": False,
        "admin_value": None,
        "handling": "api",
        "decision": "unreviewed",
        "execution": "pending",
        "submitted_at": SUBMITTED,
        "family_duid": 7001,
        "family_name": "Sample",
        "member_name": "Pat Sample",
        "version": 1,
        "resolution_action": None,
        "resolution_note": None,
        "resolution_at": None,
        "resolution_by": None,
        **(unread if values.get("entity_kind") == "family" else {}),
    } | values


def shape(change, *, updates_on=True):
    """``census_changes.shape``, for a site whose ParishSoft update is on.

    A test about a site with it off (#3713), where people enter every change by
    hand, says so.
    """
    from parishkit.stewardship.reports import census_changes

    return census_changes.shape(change, updates_on=updates_on)
