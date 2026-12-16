"""Each Family's Registration date, from ParishSoft's contribution summary (#3306).

ParishSoft's Family reads do not return the date its own screens call the
Registration date. ``membership_Date`` in the v2 contribution summary does,
on one row for each Family, whether it gives or not. Those rows also hold
giving totals, names and addresses: each page is cut to ``FIELDS`` as soon as
it is decoded, so nothing else of it is held, stored or logged.

The date is read last in a full load and is optional. A read that fails, or
that is not complete, keeps the dates the previous data had and logs a
WARNING; it never fails the refresh.
"""

import logging

import requests

from parishkit.parishsoft import ParishSoftAPIError
from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    PageContract,
    read_pages,
)
from parishkit.parishsoft_transport import InvalidSourceResponse
from parishkit.retry import RetryError

from .canonical import InvalidSourcePayload
from .corpus import _date, _id
from .failures import record_load_budget
from .snapshots import reconstruct_snapshot

# The date's field in a Family's stored record: an ISO calendar date. A
# Family without a date has no such field.
FIELD = "registrationDate"
# All that is kept of a summary row, and only while the pages are read.
FIELDS = ("recordCount", "organizationID", "family_DUID", "membership_Date")
# Every Family, those that never gave included. ``startRowIndex`` is a page
# number from 1, despite its name, and every row carries the total.
REQUEST = {
    "includeNonGivers": True,
    "includeZeroDollarContributions": True,
    "postDate_Low": "1900-01-01",
    "postDate_High": "2100-01-01",
}
PAGES = PageContract(
    "maximumRows", "startRowIndex", envelope=False, total_field="recordCount"
)
MAXIMUM_PAGES = 200
# What ParishSoft holds for "no date", besides an empty value.
NO_DATE = frozenset({"0001-01-01", "1900-01-01"})
# A failed read of ParishSoft. Lost ownership, changed scope and the like are
# not among them, and stop the refresh as they do for every other read.
READ_FAILURES = (
    IncompleteSourceCollection,
    InvalidSourcePayload,
    InvalidSourceResponse,
    ParishSoftAPIError,
    RetryError,
    requests.RequestException,
)


def _identify(row):
    """A row's organization (ParishSoft may leave it out) and Family DUID."""
    organization = row["organizationID"]
    if organization is not None and type(organization) is not int:
        raise IncompleteSourceCollection("Source summary organization is invalid.")
    return organization, _id(row["family_DUID"])


def read_registration_dates(client):
    """Every Family's date by its source key, or None where it has none.

    ``client`` is the load's coherent client, with its organization
    validated. A key that reaches several organizations may answer with other
    organizations' Families, which are dropped. A row whose date cannot be
    read is left out. A repeated page, a total that changes or is not
    reached, and an answer without a single date each raise.
    """
    organization = client.expected_organization_id
    received, total = 0, None

    def fetch(paging):
        """One page cut to ``FIELDS``; nothing is asked past the total."""
        nonlocal received, total
        if total is not None and received >= total:
            return []
        page = client.post_uncached(
            f"offering/{organization}/contribution/summary/list", REQUEST | paging
        )
        if type(page) is not list or any(type(row) is not dict for row in page):
            raise IncompleteSourceCollection("Source summary page is invalid.")
        received += len(page)
        if page:
            total = page[0].get("recordCount")
        return [{field: row.get(field) for field in FIELDS} for row in page]

    rows = read_pages(
        fetch,
        contract=PAGES,
        identify=_identify,
        maximum_pages=MAXIMUM_PAGES,
    )
    several = (client.organizations_reached or 0) > 1
    dates = {}
    for row in rows:
        if several and row["organizationID"] != organization:
            continue
        try:
            # The calendar date as written: its midnight names no zone.
            day = _date(row["membership_Date"])
        except InvalidSourcePayload:
            continue
        dates[str(row["family_DUID"])] = None if day in NO_DATE else day
    if not any(dates.values()):
        raise IncompleteSourceCollection("Source summary holds no date.")
    return dates


def known_registration_dates(snapshot_id):
    """The dates one snapshot's Family records hold, by source key."""
    if snapshot_id is None:
        return {}
    families = reconstruct_snapshot(snapshot_id, kinds=("family",))["family"]
    return {key: row[FIELD] for key, row in families.items() if FIELD in row}


def add_registration_dates(client, families, *, base_id, task_id):
    """Add each Family's Registration date to its normalized record, in place.

    ``families`` is a load's Family collection. A Family the read gives no
    answer for keeps the date it has in ``base_id``, the snapshot the load is
    based on, if any. A failed read logs its error's type and nothing else of
    it; one stopped by the load's own time bound also leaves the timeout entry
    every other read does (#834).
    """
    from parishkit.stewardship.observability import (
        Event,
        FailureKind,
        class_name_of,
        emit,
    )

    try:
        dates = read_registration_dates(client)
    except READ_FAILURES as error:
        dates = {}
        record_load_budget(error, task_id)
        # After retries, what stopped the last attempt says more.
        cause = error.last_exception if isinstance(error, RetryError) else error
        emit(
            Event.TASK_STARTED,
            level=logging.WARNING,
            task_id=task_id,
            failure_kind=FailureKind.REGISTRATION_DATES_UNREAD,
            error_class=class_name_of(cause),
        )
    if families.keys() - dates.keys():
        dates = known_registration_dates(base_id) | dates
    for key, row in families.items():
        if dates.get(key):
            row[FIELD] = dates[key]
