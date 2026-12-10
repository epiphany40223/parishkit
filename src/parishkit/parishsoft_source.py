"""Opt-in coherent-source client using shared loaders and published v2 contracts.

Existing ParishKit tools keep ParishSoftClient's legacy behavior. This client
translates loader pagination options to the endpoint's actual wire fields,
refuses partial collections and disables every disk-cache operation. Pair it
with BoundedSourceSession for finite per-attempt transport and owning fences.
"""

import re
import time
from dataclasses import replace

from parishkit.config import ConfigError
from parishkit.parishsoft import ParishSoftClient
from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    PageContract,
    ShiftedSourceScan,
    SourceLoadBudgetExceeded,
    read_pages,
)

PAGE = PageContract("PageSize", "PageNumber", envelope=True)
# The most organization records one key may reach (#1554): far above any
# diocese, and a bound on a malformed or hostile answer.
MAXIMUM_ORGANIZATIONS = 10000


class SourceOrganizationMismatch(IncompleteSourceCollection):
    """A fresh organization response did not prove the configured tenant identity."""


# The longest organization name kept for display (#1554).
MAXIMUM_ORGANIZATION_NAME = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def organization_name(value):
    """The display name ParishSoft reports for an organization, or None (#1554).

    ``value`` is a record's ``organizationReportName``. It is trimmed, runs
    of white space become one space, control characters are removed and it
    is cut to ``MAXIMUM_ORGANIZATION_NAME`` characters. A value that is not
    text, or is empty once cleaned, is no name. The name is display text
    only: the organization ID stays the identity.
    """
    if type(value) is not str:
        return None
    # White space first, so a tab or line break between words is a space,
    # then the remaining control characters.
    cleaned = " ".join(_CONTROL.sub("", " ".join(value.split())).split())
    return cleaned[:MAXIMUM_ORGANIZATION_NAME].rstrip() or None


def organization_records(rows, *, allow_empty=False):
    """Check an ``organizations/search`` answer and return its records.

    The answer must be a list of at most ``MAXIMUM_ORGANIZATIONS`` records,
    each with a positive integer ``organizationID``, none repeated, and at
    least one unless ``allow_empty`` (the setup lookup reports an empty list
    itself, #1554). Returns ``(organization ID, record)`` pairs in answer
    order; anything else is ``IncompleteSourceCollection``.
    """
    if (
        type(rows) is not list
        or not (0 if allow_empty else 1) <= len(rows) <= MAXIMUM_ORGANIZATIONS
        or any(type(row) is not dict for row in rows)
    ):
        raise IncompleteSourceCollection("Source organization response is incomplete.")
    identities = [_identifier(row, "organizationID") for row in rows]
    if len(set(identities)) != len(identities):
        raise IncompleteSourceCollection("Source organization response is incomplete.")
    return list(zip(identities, rows, strict=True))


POST_CONTRACTS = {
    "families/search": (
        PageContract(
            "pageSize",
            "pageNumber",
            envelope=False,
            total_field="totalResults",
            ordinal_field="rowNumber",
        ),
        "familyDUID",
    ),
    "members/search": (
        PageContract(
            "maximumRows",
            "startRowIndex",
            envelope=False,
            zero_probe=True,
            total_field="recordCount",
            ordinal_field="rowNum",
        ),
        "memberDUID",
    ),
    "members/contact/list": (
        PageContract("limit", "offset", envelope=False, zero_probe=True),
        "memberDUID",
    ),
}
GET_CONTRACTS = (
    (
        r"families/workgroup/list",
        replace(
            PAGE, envelope=False, total_field="recordCount", ordinal_field="rowNum"
        ),
        "workgroupDUID",
    ),
    (r"families/workgroup/[1-9][0-9]*/list", PAGE, "familyId"),
    (r"members/workgroup/lookup/list", PAGE, "id"),
    (r"members/workgroup/[1-9][0-9]*/list", PAGE, "memberId"),
    (r"ministry/type/list", PAGE, "id"),
    (r"ministry/[1-9][0-9]*/minister/list", PAGE, "roster"),
    (r"offering/pledge/list", PAGE, "pledgeID"),
    (r"offering/contributiondetail/list", PAGE, "contributionID"),
)
# Each paged endpoint's collection, by the shared loader's progress name
# (parishsoft_pagination.SOURCE_COLLECTIONS), so a shifted read names what
# shifted (#2911). Every POST_CONTRACTS key and GET_CONTRACTS pattern has
# one; a test checks they match.
COLLECTIONS = (
    (r"families/search", "families"),
    (r"members/search", "members"),
    (r"members/contact/list", "member_contactinfos"),
    (r"families/workgroup/list", "family_workgroups"),
    (r"families/workgroup/[1-9][0-9]*/list", "family_workgroup_memberships"),
    (r"members/workgroup/lookup/list", "member_workgroups"),
    (r"members/workgroup/[1-9][0-9]*/list", "member_workgroup_memberships"),
    (r"ministry/type/list", "ministry_types"),
    (r"ministry/[1-9][0-9]*/minister/list", "ministry_roster"),
    (r"offering/pledge/list", "pledges"),
    (r"offering/contributiondetail/list", "contributions"),
)


def collection_name(endpoint):
    """The collection a paged ``endpoint`` reads (``COLLECTIONS``), or None."""
    return next(
        (name for pattern, name in COLLECTIONS if re.fullmatch(pattern, endpoint)),
        None,
    )


def _identifier(row, field):
    """Do not coerce strings, booleans or nullable primary source identities."""
    value = row.get(field)
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise IncompleteSourceCollection("Source record identity is unavailable.")
    return value


def _roster_identity(row):
    """One Member may have several roles/events/dated memberships in a ministry."""
    member = _identifier(row, "memberId")
    parts = []
    for field in ("ministryTypeId", "ministryRoleId", "ministryEventId"):
        value = row.get(field)
        if value is not None and (type(value) is not int or not 0 <= value < 2**31):
            raise IncompleteSourceCollection("Source roster identity is invalid.")
        parts.append(value)
    start = row.get("startDate")
    if start is not None and (type(start) is not str or len(start) > 40):
        raise IncompleteSourceCollection("Source roster date is invalid.")
    return member, *parts, start


class CoherentParishSoftClient(ParishSoftClient):
    """A single load's tenant, request and byte budget with strict collection reads."""

    def __init__(
        self,
        config,
        *,
        organization_id,
        session,
        retry_policy=None,
        maximum_requests=10000,
        maximum_bytes=128 * 1024 * 1024,
        maximum_seconds=900,
    ):
        """Resource limits fail the whole scan; none truncates a successful result."""
        if (
            type(organization_id) is not int
            or not 1 <= organization_id < 2**31
            or type(maximum_requests) is not int
            or not 1 <= maximum_requests <= 100000
            or type(maximum_bytes) is not int
            or not 1 <= maximum_bytes <= 1024**3
            or type(maximum_seconds) is not int
            or not 1 <= maximum_seconds <= 7200
        ):
            raise ValueError("Invalid coherent source identity or resource bounds.")
        super().__init__(
            replace(config, cache_enabled=False),
            session=session,
            retry_policy=retry_policy,
        )
        self.expected_organization_id = organization_id
        self.maximum_requests, self.maximum_bytes = maximum_requests, maximum_bytes
        self.maximum_seconds = maximum_seconds
        self.deadline = time.monotonic() + maximum_seconds
        self.request_count = self.response_bytes = 0

    def _budget_exceeded(self):
        """The time-bound error, with the bound and the time the load ran."""
        elapsed = time.monotonic() - (self.deadline - self.maximum_seconds)
        return SourceLoadBudgetExceeded(
            "Source load exceeds its time bound.",
            limit_seconds=self.maximum_seconds,
            elapsed_seconds=int(elapsed),
        )

    def _request(self, operation):
        """Apply aggregate body bounds in addition to finite HTTP attempts."""
        if self.request_count >= self.maximum_requests:
            raise IncompleteSourceCollection("Source load exceeds its request bound.")
        if time.monotonic() >= self.deadline:
            raise self._budget_exceeded()
        self.request_count += 1
        response = super()._request(operation)
        self.response_bytes += len(response.content)
        if self.response_bytes > self.maximum_bytes:
            raise IncompleteSourceCollection("Source load exceeds its byte bound.")
        if time.monotonic() >= self.deadline:
            raise self._budget_exceeded()
        return response

    def validate_organization(self):
        """A new load always validates the tenant without cached identity shortcuts."""
        return self.validate_organization_uncached()

    def validate_organization_uncached(self):
        """Prove the key reaches the configured organization before any scoped read.

        The answer must be a bounded list of well-formed organization records
        (a positive integer ``organizationID`` each, none repeated). A key may
        reach several organizations (#1554): it is accepted when exactly one
        record is the configured organization, and ``expected_organization``,
        when configured, is checked against that record only. A key that does
        not reach the configured organization is ``SourceOrganizationMismatch``,
        which no retry can pass. ``organizations_reached`` records how many
        organizations the key reaches, so the load drops other organizations'
        records (``_own_organization``) and its evidence can say so; with one,
        every collection is read exactly as before.
        """
        self._organization_id = None
        self.organizations_reached = None
        self.other_organization_skipped = {}
        self.kept_members = None
        self.other_organization_families = set()
        self.families_without_members = 0
        self.organization_name = None
        rows = super().post_uncached("organizations/search", {})
        identities = [identity for identity, _ in organization_records(rows)]
        if self.expected_organization_id not in identities:
            raise SourceOrganizationMismatch(
                "Source organization is not the expected tenant."
            )
        row = rows[identities.index(self.expected_organization_id)]
        if self.config.expected_organization is not None and (
            type(row.get("organizationReportName")) is not str
            or not row["organizationReportName"].strip()
        ):
            raise IncompleteSourceCollection(
                "Source organization response is incomplete."
            )
        if (
            self.config.expected_organization is not None
            and row.get("organizationReportName") != self.config.expected_organization
        ):
            raise SourceOrganizationMismatch(
                "Source organization is not the expected tenant."
            )
        self.organizations_reached = len(rows)
        # Display text for the portal (#1554); never compared or matched.
        self.organization_name = organization_name(row.get("organizationReportName"))
        self._organization_id = self.expected_organization_id
        return self._organization_id

    def _guard(self):
        """A configured numeric ID is not proof that the key resolves to that tenant."""
        if self._organization_id != self.expected_organization_id:
            raise IncompleteSourceCollection(
                "Source organization has not been validated."
            )

    def get_uncached(self, endpoint, params=None):
        """Validate whole-list lookup identities before shared loaders build dicts."""
        self._guard()
        field = None
        if endpoint == "families/group/lookup/list":
            field = "famGroupID"
        elif re.fullmatch(r"offering/[1-9][0-9]*/funds", endpoint):
            if endpoint != f"offering/{self.expected_organization_id}/funds":
                raise IncompleteSourceCollection(
                    "Source fund catalog has another tenant."
                )
            field = "fundId"
        value = super().get_uncached(endpoint, params)
        if field is not None:
            if type(value) is not list or len(value) > 100000:
                raise IncompleteSourceCollection("Source lookup collection is invalid.")
            identities = set()
            for row in value:
                if type(row) is not dict:
                    raise IncompleteSourceCollection("Source lookup record is invalid.")
                identifier = _identifier(row, field)
                if identifier in identities:
                    raise IncompleteSourceCollection(
                        "Source lookup repeats an identity."
                    )
                identities.add(identifier)
        return value

    def get_paginated(self, endpoint, params=None, **legacy_options):
        """Map each supported shared GET loader to its published envelope contract."""
        self._guard()
        for pattern, contract, identity in GET_CONTRACTS:
            if re.fullmatch(pattern, endpoint):
                return self._pages(
                    "GET", endpoint, params, contract, identity, legacy_options
                )
        raise IncompleteSourceCollection("Unsupported coherent source GET collection.")

    def post_uncached(self, endpoint, payload=None):
        """Direct shared POST reads also require the validated organization guard."""
        self._guard()
        return super().post_uncached(endpoint, payload)

    def post_paginated(self, endpoint, payload=None, **legacy_options):
        """Translate legacy parameter spelling/origin without changing other tools."""
        self._guard()
        if endpoint not in POST_CONTRACTS:
            raise IncompleteSourceCollection(
                "Unsupported coherent source POST collection."
            )
        contract, identity = POST_CONTRACTS[endpoint]
        return self._pages(
            "POST", endpoint, payload, contract, identity, legacy_options
        )

    def _pages(self, method, endpoint, parameters, contract, identity, legacy_options):
        """Use contract paging fields, never permit inherited caller paging filters."""
        if set(legacy_options) - {"limit", "limit_name", "offset_name", "offset_type"}:
            raise ValueError("Unsupported coherent source pagination options.")
        if parameters is not None and (
            type(parameters) is not dict
            or any(type(name) is not str for name in parameters)
        ):
            raise ValueError("Source collection parameters must be a mapping.")
        parameters = dict(parameters or {})
        if any(
            name.casefold()
            in {
                "limit",
                "offset",
                "pagesize",
                "pagenumber",
                "maximumrows",
                "startrowindex",
            }
            for name in parameters
        ):
            raise ValueError("Source collection parameters cannot override pagination.")
        if method == "POST":
            tenant_field = "organizationIDs"
        elif endpoint in {"ministry/type/list", "members/workgroup/lookup/list"}:
            tenant_field = "organizationId"
        elif endpoint.startswith("offering/"):
            tenant_field = (
                "OrganizationID"
                if endpoint == "offering/pledge/list"
                else "OrganizationId"
            )
        else:
            tenant_field = None
        expected = (
            [self.expected_organization_id]
            if method == "POST"
            else self.expected_organization_id
        )
        for name, value in parameters.items():
            if name.casefold() not in {"organizationid", "organizationids"}:
                continue
            if (
                name != tenant_field
                or value != expected
                or (
                    method == "POST"
                    and (
                        type(value) is not list
                        or any(type(key) is not int for key in value)
                    )
                )
                or (method == "GET" and type(value) is not int)
            ):
                raise IncompleteSourceCollection(
                    "Source collection has another or ambiguous tenant."
                )
        if tenant_field:
            parameters[tenant_field] = expected

        def fetch(paging):
            """Every page goes through the aggregate budget and shared retry policy."""
            values = parameters | paging
            if method == "POST":
                return super(CoherentParishSoftClient, self).post_uncached(
                    endpoint, values
                )
            return super(CoherentParishSoftClient, self).get_uncached(endpoint, values)

        try:
            rows = read_pages(
                fetch,
                contract=contract,
                identify=_roster_identity
                if identity == "roster"
                else lambda row: _identifier(row, identity),
                page_size=legacy_options.get("limit", 500),
            )
        except ShiftedSourceScan as error:
            # The page reader knows which check failed but not what it read;
            # name the collection here, so the log says which one shifted.
            if error.collection is None:
                error.collection = collection_name(endpoint)
            raise
        # Legacy normalization accepts a sequence of email strings for general
        # tool callers. The provider DTO requires one text field: validate it
        # before that helper could erase the evidence of a malformed response.
        email_field = {
            "families/search": "eMailAddress",
            "members/search": "emailAddress",
        }.get(endpoint)
        if email_field and any(
            row.get(email_field) is not None and type(row[email_field]) is not str
            for row in rows
        ):
            raise IncompleteSourceCollection("Source email DTO field is not text.")
        # The request was scoped to the configured organization above; a key
        # that reaches several may still answer with other organizations'
        # records, which are dropped and counted here (#1554).
        try:
            return self._own_organization(endpoint, rows)
        except ConfigError:
            raise IncompleteSourceCollection(
                "Source record organization is unavailable."
            ) from None
