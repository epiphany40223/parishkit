"""Stand-in for ParishSoft's v2 API, serving the synthetic parish.

The fake lets the unmodified source loaders run in the LOCAL environment:
setup loading, full refreshes and giving reads all go
through their real code against this server. It is a standard-library HTTP
server with no dependency beyond the package, implements only the read
endpoints the application uses plus the one Member contact PUT census
publication sends (see "Endpoint contract" and "Fake ParishSoft writes" in
docs/specs/stewardship/local-environment/spec.md), has no control endpoint,
injects no faults, and answers 401 with an empty body to any request without
the fixed ``LOCAL_PARISHSOFT_KEY``.

It reads its configuration file once at start, including any operator edits
to the generated parish (``fake_edits``). An accepted contact PUT is
recorded as one more edit and written back to that file (#1884), so it
survives restarts. Apart from one comparison of the current time with
``release_at`` (which decides whether the late-added Family is served yet),
every response depends only on that file's contents, and ordering within
every collection is stable across pages and calls.
"""

import copy
import json
import logging
import math
import os
import re
import sys
import threading
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import DeploymentProfile, load_deployment

from . import LOCAL_PARISHSOFT_KEY
from .fake_contact import contact_edit
from .fake_edits import MAXIMUM_EDITS, EditError, apply_edit, apply_edits, rederive
from .synthetic_parish import MAXIMUM_FAMILIES, generate, membership_date

LOGGER = logging.getLogger(__name__)
BASE_PATH = "/api/v2/"
DEFAULT_PORT = 8080
DEFAULT_BIND = "0.0.0.0"
MAXIMUM_PAGE_SIZE = 500
MAXIMUM_BODY_BYTES = 65536
CONFIGURATION_FIELDS = frozenset({"seed", "families", "anchor_date", "release_at"})
# Multi-organization mode (#1554): how many other organizations the fixed key
# also reaches. 0 (the default) is a key for the synthetic organization alone.
MAXIMUM_OTHER_ORGANIZATIONS = 2
# Identities of the other organizations' records, far above the generator's.
OTHER_BASE = 990_000_000
# An other organization that holds Families is a small generated parish of its
# own (#1554): this many Families, its record identities shifted by this much
# per organization, so none is shared with the synthetic parish's.
OTHER_FAMILIES = 12
OTHER_IDENTITY_SPAN = 100_000_000
_IDENTIFIER = r"([1-9][0-9]*)"


class _Reply(Exception):
    """A non-success status (401, 400, 404 or 405) with an empty body."""

    def __init__(self, status):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class FakeConfiguration:
    """The file ``up`` writes: seed, Family count, anchor date and release instant.

    ``edits`` is the operator's optional list of changes to the generated
    parish (``fake_edits``, #1780), replayed in order when the fake starts.
    """

    seed: int
    families: int
    anchor_date: date
    release_at: datetime | None
    edits: tuple = ()
    other_organizations: int = 0

    @classmethod
    def parse(cls, document):
        """Validate exactly the documented fields; anything else is a bad file."""
        if (
            type(document) is not dict
            or not set(document) >= CONFIGURATION_FIELDS
            or not set(document)
            <= CONFIGURATION_FIELDS | {"edits", "other_organizations"}
        ):
            raise ValueError("The fake ParishSoft configuration has unexpected fields.")
        seed, families = document["seed"], document["families"]
        if (
            type(seed) is not int
            or not 0 <= seed < 2**63
            or type(families) is not int
            or not 1 <= families <= MAXIMUM_FAMILIES
        ):
            raise ValueError("The fake ParishSoft seed or Family count is invalid.")
        anchor = document["anchor_date"]
        if type(anchor) is not str or date.fromisoformat(anchor).isoformat() != anchor:
            raise ValueError("The fake ParishSoft anchor date is invalid.")
        release = document["release_at"]
        if release is not None:
            if type(release) is not str:
                raise ValueError("The fake ParishSoft release instant is invalid.")
            release = datetime.fromisoformat(release)
            if release.tzinfo is None or release.utcoffset() is None:
                raise ValueError("The fake ParishSoft release instant needs a zone.")
        edits = document.get("edits", [])
        if type(edits) is not list or len(edits) > MAXIMUM_EDITS:
            raise ValueError("The fake ParishSoft edits list is invalid.")
        others = document.get("other_organizations", 0)
        if type(others) is not int or not 0 <= others <= MAXIMUM_OTHER_ORGANIZATIONS:
            raise ValueError("The fake ParishSoft other organizations are invalid.")
        return cls(
            seed,
            families,
            date.fromisoformat(anchor),
            release,
            tuple(edits),
            others,
        )

    @classmethod
    def read(cls, path):
        """Read the mounted configuration file once."""
        return cls.parse(json.loads(Path(path).read_text(encoding="utf-8")))


def _int(value, *, low=0, high=2**31 - 1):
    """A bounded integer from JSON or a query string; anything else is a 400."""
    if type(value) is str and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            raise _Reply(400) from None
    if type(value) is not int or isinstance(value, bool) or not low <= value <= high:
        raise _Reply(400)
    return value


def _paging(parameters, size_field, position_field, *, zero_origin=False):
    """Page size and 1-based page number from a request's paging fields.

    Missing fields default to the largest page and the first page. Endpoints
    whose position field is documented as zero-based answer both 0 and 1 with
    the first page, as the application's pagination probe expects.
    """
    size = _int(parameters.get(size_field, MAXIMUM_PAGE_SIZE), low=1)
    if size > MAXIMUM_PAGE_SIZE:
        raise _Reply(400)
    position = _int(parameters.get(position_field, 1), low=0 if zero_origin else 1)
    return size, max(position, 1)


def _page(rows, size, number):
    """The rows of one page, in the collection's stable order."""
    start = (number - 1) * size
    return rows[start : start + size]


def _envelope(rows, size, number):
    """The published envelope with internally consistent paging metadata."""
    total = len(rows)
    return {
        "data": _page(rows, size, number),
        "pagingInfo": {
            "totalRecords": total,
            "totalPages": math.ceil(total / size),
            "pageSize": size,
            "pageNumber": number,
        },
    }


def _counted(rows, size, number, total_field, ordinal_field):
    """A bare page whose rows carry the collection total and a 1-based ordinal."""
    start = (number - 1) * size
    return [
        {**row, total_field: len(rows), ordinal_field: start + offset + 1}
        for offset, row in enumerate(_page(rows, size, number))
    ]


def _date_parameter(parameters, name, *, required):
    """An ISO civil date from a query string, or None when optional and absent."""
    value = parameters.get(name)
    if value is None:
        if required:
            raise _Reply(400)
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise _Reply(400) from None


def _owned(rows, organization, *fields):
    """``rows`` with each organization field set to ``organization``."""
    return [{**row, **dict.fromkeys(fields, organization)} for row in rows]


class _Tenant:
    """What another reachable organization's own scoped requests answer (#1554).

    ``parish`` is the organization's own generated parish, served whole (it
    has no late-added Family held back) with every row naming the
    organization as the real DTOs do; without one the organization holds
    nothing, and every one of its scoped requests answers an empty
    collection. The rosters are found by identity, which no other
    organization's records share (``OTHER_IDENTITY_SPAN``).
    """

    def __init__(self, organization, parish=None):
        """Precompute every collection the organization's requests answer."""
        empty = parish is None
        view = None if empty else _View(parish, True)
        self.families = [] if empty else view.families
        self.members = [] if empty else view.members
        self.contacts = [] if empty else view.contacts
        self.member_by_id = {} if empty else view.member_by_id
        self.ministries = (
            [] if empty else _owned(parish.ministries, organization, "organizationId")
        )
        self.family_workgroups = (
            []
            if empty
            else _owned(
                parish.family_workgroups,
                organization,
                "ownerOrganizationID",
                "sourceOrganizationID",
            )
        )
        self.member_workgroups = (
            []
            if empty
            else _owned(parish.member_workgroups, organization, "ownerOrganizationId")
        )
        self.funds = [] if empty else parish.funds
        # The generator already names the organization on giving rows.
        self.pledges = [] if empty else parish.pledges
        self.contributions = [] if empty else parish.contributions
        self.rosters = {
            name: {} if empty else getattr(parish, name)
            for name in (
                "family_workgroup_rosters",
                "member_workgroup_rosters",
                "ministry_rosters",
            )
        }


class _Others:
    """The other organizations a multi-organization key reaches (#1554).

    Each is answered two ways. Its own scoped requests (``tenants``) answer
    as a parish of its own: the first, third, ... other organization is a
    small generated parish (``OTHER_FAMILIES`` Families, every collection
    the loads read, consistent with each other), so choosing it in the setup
    wizard loads it; the second holds nothing at all, so the wizard greys it
    and a load of it is refused as empty.

    And the synthetic organization's scoped searches and lists answer with
    some records naming each other organization after the parish's own, as
    a key that reaches several organizations may: two Members (of a Family
    the synthetic parish does not have) with their contact rows, a Ministry
    type, a Family and a Member WorkGroup, and a copy of the synthetic
    parish's newest pledge and contribution of each fund (so a load's fund
    and recent date queries return some). The application must drop them
    all; none reaches its data. Records of collections whose requests take
    no organization (Family groups, rosters) are not added there.
    """

    def __init__(self, parish, count):
        """Build ``count`` other organizations' records, deterministically."""
        self.organizations, self.members, self.contacts = [], [], []
        self.ministries, self.family_workgroups, self.member_workgroups = [], [], []
        self.pledges, self.contributions = [], []
        self.tenants = {}
        serial = iter(range(OTHER_BASE + 1, OTHER_BASE + 10_000))
        for index in range(count):
            organization = parish.organization_id + index + 1
            name = f"Neighboring Parish {index + 1}"
            self.organizations.append(
                {"organizationID": organization, "organizationReportName": name}
            )
            self.tenants[organization] = _Tenant(
                organization,
                None
                if index % 2
                else generate(
                    parish.seed + index + 1,
                    OTHER_FAMILIES,
                    date.fromisoformat(parish.anchor_date),
                    organization_id=organization,
                    organization_name=name,
                    identity_offset=(index + 1) * OTHER_IDENTITY_SPAN,
                ),
            )
            family = next(serial)
            for _ in range(2):
                member = next(serial)
                self.members.append(
                    {
                        "memberDUID": member,
                        "familyDUID": family,
                        "firstName": "Other",
                        "lastName": f"Parish {index + 1}",
                        "emailAddress": None,
                        "organizationID": organization,
                        "ownerOrganizationID": organization,
                    }
                )
                self.contacts.append(
                    {
                        "memberDUID": member,
                        "familyDUID": family,
                        "ownerOrganizationID": organization,
                    }
                )
            self.ministries.append(
                {
                    "id": next(serial),
                    "name": f"Neighboring Parish {index + 1} Ministry",
                    "active": True,
                    "organizationId": organization,
                }
            )
            self.family_workgroups.append(
                {
                    "workgroupDUID": next(serial),
                    "workgroupName": f"Neighboring Parish {index + 1} WorkGroup",
                    "workgroupID": next(serial),
                    "ownerOrganizationID": organization,
                    "sourceOrganizationID": organization,
                }
            )
            self.member_workgroups.append(
                {
                    "id": next(serial),
                    "name": f"Neighboring Parish {index + 1} Members",
                    "ownerOrganizationId": organization,
                }
            )
            for rows, field, day, kind in (
                (parish.pledges, "fundID", "pledgeStartDate", "pledge"),
                (parish.contributions, "fundId", "contributionDate", "contribution"),
            ):
                newest = {}
                for row in rows:
                    if row[field] not in newest or row[day] > newest[row[field]][day]:
                        newest[row[field]] = row
                for row in newest.values():
                    if kind == "pledge":
                        self.pledges.append(
                            {
                                **row,
                                "pledgeID": next(serial),
                                "organizationID": organization,
                                "familyID": family,
                            }
                        )
                    else:
                        self.contributions.append(
                            {
                                **row,
                                "contributionID": next(serial),
                                "organizationId": organization,
                                "familyId": family,
                                "pledgeId": None,
                            }
                        )


class _View:
    """The collections visible before or after the late-added Family's release."""

    def __init__(self, parish, released, others=None):
        hidden = () if released else (parish.late_family_id,)
        organization = parish.organization_id
        # Members and contact rows name their organization as the real DTOs
        # do (#1554); the generated parish itself does not carry the fields.
        self.families = [f for f in parish.families if f["familyDUID"] not in hidden]
        self.members = _owned(
            [m for m in parish.members if m["familyDUID"] not in hidden],
            organization,
            "organizationID",
            "ownerOrganizationID",
        )
        self.contacts = _owned(
            [c for c in parish.contacts if c["familyDUID"] not in hidden],
            organization,
            "ownerOrganizationID",
        )
        self.family_by_id = {row["familyDUID"]: row for row in self.families}
        self.member_by_id = {row["memberDUID"]: row for row in self.members}
        # The searches answer with the other organizations' records after the
        # synthetic parish's, which the by-ID reads never see.
        if others is not None:
            self.members = self.members + others.members
            self.contacts = self.contacts + others.contacts


class FakeParishSoft:
    """Request handling for one configuration, independent of the HTTP server.

    ``handle`` takes a method, a path (with or without query string), the
    decoded JSON body for POST and PUT requests and the request headers, and
    returns ``(status, body bytes)``. Tests call it directly; the HTTP handler
    and the in-process transport adapters are thin wrappers around it. ``now``
    is injectable so tests can move past ``release_at`` without waiting.
    ``record(edits)`` stores the whole edits list after a contact PUT adds
    one (the command writes it to the configuration file); without it the
    fake refuses every PUT, so a fake that cannot keep a write never takes
    one.
    """

    def __init__(self, configuration, *, parish=None, now=None, record=None):
        """Generate the parish once and apply the operator's edits.

        Both release views are precomputed from the edited parish, so every
        response reflects the edits; an edit the parish cannot take raises
        ``ValueError`` and the fake does not start.
        """
        if not isinstance(configuration, FakeConfiguration):
            raise TypeError("A FakeConfiguration is required.")
        self.configuration = configuration
        self.parish = apply_edits(
            parish
            or generate(
                configuration.seed, configuration.families, configuration.anchor_date
            ),
            configuration.edits,
        )
        self.organization_id = self.parish.organization_id
        self.now = now or (lambda: datetime.now(UTC))
        self.record = record
        # One contact PUT at a time: each replaces the parish and its views.
        self._write_lock = threading.Lock()
        self.views = self._views(self.parish)
        self._routes = self._build_routes()

    def _views(self, parish):
        """Both release views of ``parish``; one only with ``release_at: null``."""
        configuration = self.configuration
        self.others = (
            _Others(parish, configuration.other_organizations)
            if configuration.other_organizations
            else None
        )
        views = {False: _View(parish, False, self.others)}
        if configuration.release_at is not None:
            views[True] = _View(parish, True, self.others)
        return views

    def _with_others(self, rows, name):
        """``rows`` and, in multi-organization mode, the others' ``name`` rows."""
        if self.others is None:
            return rows
        return rows + getattr(self.others, name)

    def _tenants(self):
        """The other reachable organizations' own answers, in organization order."""
        return [] if self.others is None else list(self.others.tenants.values())

    def released(self):
        """Whether the late-added Family is served: the fake's one clock read."""
        release_at = self.configuration.release_at
        return release_at is not None and self.now() >= release_at

    def view(self):
        return self.views[self.released()]

    # -- Dispatch ---------------------------------------------------------------

    def handle(self, method, path, body=None, headers=None):
        """Authenticate, route and answer one request."""
        headers = {name.lower(): value for name, value in (headers or {}).items()}
        try:
            if headers.get("x-api-key") != LOCAL_PARISHSOFT_KEY:
                raise _Reply(401)
            parts = urlsplit(path)
            if not parts.path.startswith(BASE_PATH):
                raise _Reply(404)
            endpoint = parts.path[len(BASE_PATH) :]
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            for pattern, verbs in self._routes:
                match = pattern.fullmatch(endpoint)
                if match is None:
                    continue
                if method not in verbs:
                    raise _Reply(405)
                parameters = body if method in ("POST", "PUT") else query
                if type(parameters) is not dict:
                    raise _Reply(400)
                value = verbs[method](parameters, *map(int, match.groups()))
                if method == "PUT":
                    # A successful write answers with no body, as the real
                    # contact PUT may.
                    return 200, b""
                return 200, json.dumps(value, separators=(",", ":")).encode("utf-8")
            raise _Reply(404)
        except _Reply as reply:
            return reply.status, b""

    def _build_routes(self):
        """The read endpoints, each with its permitted method."""
        routes = [
            ("organizations/search", {"POST": self._organizations}),
            ("families/search", {"POST": self._families_search}),
            ("members/search", {"POST": self._members_search}),
            ("members/contact/list", {"POST": self._contacts}),
            ("families/group/lookup/list", {"GET": self._family_groups}),
            ("families/workgroup/list", {"GET": self._family_workgroups}),
            (f"families/workgroup/{_IDENTIFIER}/list", {"GET": self._family_workgroup}),
            ("members/workgroup/lookup/list", {"GET": self._member_workgroups}),
            (f"members/workgroup/{_IDENTIFIER}/list", {"GET": self._member_workgroup}),
            ("ministry/type/list", {"GET": self._ministries}),
            (f"ministry/{_IDENTIFIER}/minister/list", {"GET": self._ministers}),
            (f"offering/{_IDENTIFIER}/funds", {"GET": self._funds}),
            ("offering/pledge/list", {"GET": self._pledges}),
            ("offering/contributiondetail/list", {"GET": self._contributions}),
            (
                f"offering/{_IDENTIFIER}/contribution/summary/list",
                {"POST": self._contribution_summary},
            ),
            (f"members/{_IDENTIFIER}", {"GET": self._member}),
            (f"members/{_IDENTIFIER}/contact", {"PUT": self._contact_put}),
        ]
        return [(re.compile(pattern), verbs) for pattern, verbs in routes]

    def _tenant(self, value):
        """The organization a scoped request names (#1554).

        None for the synthetic organization, whose answers the handler
        builds; another organization the key reaches answers as its own
        ``_Tenant``. Any other organization is a 404.
        """
        if value == self.organization_id:
            return None
        if self.others is None or value not in self.others.tenants:
            raise _Reply(404)
        return self.others.tenants[value]

    def _tenant_list(self, body):
        """Search bodies scope by ``organizationIDs``: exactly one organization."""
        requested = body.get("organizationIDs")
        if type(requested) is not list or len(requested) != 1:
            raise _Reply(404)
        if type(requested[0]) is not int or isinstance(requested[0], bool):
            raise _Reply(404)
        return self._tenant(requested[0])

    def _roster(self, name, identifier):
        """One roster by identity, the synthetic parish's or another's.

        Roster requests name no organization; identities are never shared
        between organizations, so at most one holds it. Unknown is a 404.
        """
        for rosters in [getattr(self.parish, name)] + [
            tenant.rosters[name] for tenant in self._tenants()
        ]:
            if identifier in rosters:
                return rosters[identifier]
        raise _Reply(404)

    # -- POST searches ----------------------------------------------------------

    def _organizations(self, body):
        """The synthetic organization, then any others the key reaches (#1554)."""
        return [self.parish.organization] + (
            [] if self.others is None else self.others.organizations
        )

    def _families_search(self, body):
        """The named organization's Families.

        The setup wizard's organization lookup asks each organization the
        key reaches for at most one Family (#1554): in multi-organization
        mode the first other organization holds some and the second none,
        so ``organizations 2`` offers one selectable and one greyed
        organization.
        """
        other = self._tenant_list(body)
        size, number = _paging(body, "pageSize", "pageNumber")
        rows = self.view().families if other is None else other.families
        return _counted(rows, size, number, "totalResults", "rowNumber")

    def _members_search(self, body):
        """The named organization's Members (the parish's with the others')."""
        other = self._tenant_list(body)
        size, number = _paging(body, "maximumRows", "startRowIndex", zero_origin=True)
        rows = self.view().members if other is None else other.members
        return _counted(rows, size, number, "recordCount", "rowNum")

    def _contacts(self, body):
        """The named organization's Member contact rows."""
        other = self._tenant_list(body)
        size, number = _paging(body, "limit", "offset", zero_origin=True)
        return _page(
            self.view().contacts if other is None else other.contacts, size, number
        )

    # -- GET lookups and lists ------------------------------------------------

    def _family_groups(self, query):
        return self.parish.family_groups

    def _family_workgroups(self, query):
        size, number = _paging(query, "PageSize", "PageNumber")
        rows = _owned(
            self.parish.family_workgroups,
            self.organization_id,
            "ownerOrganizationID",
            "sourceOrganizationID",
        )
        # The list names no organization: every reachable organization's
        # WorkGroups, the parish's first.
        rows = self._with_others(rows, "family_workgroups")
        for tenant in self._tenants():
            rows = rows + tenant.family_workgroups
        return _counted(rows, size, number, "recordCount", "rowNum")

    def _family_workgroup(self, query, identifier):
        rows = self._roster("family_workgroup_rosters", identifier)
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _member_workgroups(self, query):
        """The named organization's Member WorkGroups."""
        other = self._tenant(_int(query.get("organizationId")))
        if other is None:
            rows = self._with_others(
                _owned(
                    self.parish.member_workgroups,
                    self.organization_id,
                    "ownerOrganizationId",
                ),
                "member_workgroups",
            )
        else:
            rows = other.member_workgroups
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _member_workgroup(self, query, identifier):
        rows = self._roster("member_workgroup_rosters", identifier)
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _ministries(self, query):
        """The named organization's Ministry types."""
        other = self._tenant(_int(query.get("organizationId")))
        if other is None:
            rows = self._with_others(
                _owned(self.parish.ministries, self.organization_id, "organizationId"),
                "ministries",
            )
        else:
            rows = other.ministries
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _ministers(self, query, identifier):
        rows = self._roster("ministry_rosters", identifier)
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _funds(self, query, organization_id):
        other = self._tenant(organization_id)
        return self.parish.funds if other is None else other.funds

    def _pledges(self, query):
        """The named organization's pledges, optionally of one fund."""
        other = self._tenant(_int(query.get("OrganizationID")))
        if other is None:
            rows = self._with_others(self.parish.pledges, "pledges")
        else:
            rows = other.pledges
        if "FundID" in query:
            fund = _int(query["FundID"])
            rows = [row for row in rows if row["fundID"] == fund]
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _contributions(self, query):
        """The named organization's contributions, by fund and date if asked."""
        other = self._tenant(_int(query.get("OrganizationId")))
        if other is None:
            rows = self._with_others(self.parish.contributions, "contributions")
        else:
            rows = other.contributions
        if "FundId" in query:
            fund = _int(query["FundId"])
            rows = [row for row in rows if row["fundId"] == fund]
        start = _date_parameter(query, "StartDate", required=False)
        end = _date_parameter(query, "EndDate", required=False)
        if start is not None or end is not None:
            rows = [
                row
                for row in rows
                if (
                    start is None
                    or start <= date.fromisoformat(row["contributionDate"][:10])
                )
                and (
                    end is None
                    or date.fromisoformat(row["contributionDate"][:10]) <= end
                )
            ]
        return _envelope(rows, *_paging(query, "PageSize", "PageNumber"))

    def _contribution_summary(self, body, organization):
        """One row for each Family of the named organization, givers or not.

        Read for ``membership_Date`` alone (#3306); the name and the total
        are there because the real rows hold them. In multi-organization
        mode each other organization adds a row of its own for the parish's
        first Family, with another date, which a load must drop.
        """
        other = self._tenant(organization)
        size, number = _paging(body, "maximumRows", "startRowIndex", zero_origin=True)
        families = self.view().families if other is None else other.families
        anchor = date.fromisoformat(self.parish.anchor_date)
        rows = [
            {
                "organizationID": organization,
                "family_DUID": family["familyDUID"],
                "lastName": family["lastName"],
                "membership_Date": membership_date(family["familyDUID"], anchor),
                "totalContributions": 1250,
            }
            for family in families
        ]
        if other is None and self.others is not None:
            rows += [
                rows[0] | {"membership_Date": "1950-01-01T00:00:00"} | named
                for named in (
                    {"organizationID": row["organizationID"]}
                    for row in self.others.organizations
                )
            ]
        return _counted(rows, size, number, "recordCount", "rowNum")

    def _member(self, query, identifier):
        """One Member by identity, the parish's or another organization's."""
        for members in [self.view().member_by_id] + [
            tenant.member_by_id for tenant in self._tenants()
        ]:
            if identifier in members:
                return members[identifier]
        raise _Reply(404)

    # -- The one write ----------------------------------------------------------

    def _contact_put(self, body, identifier):
        """Apply and record one Member contact PUT (#1884); see ``fake_contact``.

        The new edit is applied to a copy of the parish, the whole edits list
        is stored through ``record``, and only then do the parish and views
        the fake serves change, so a refused or unstored write changes
        nothing. A Member the fake does not serve is a 404 and a body or
        value it cannot take a 400. A write past the edits list's bound, or
        a failure to store it, is a 503, which the publish worker treats as
        a write that may not have happened (``write_unavailable``): the
        payload is fine, the fake just cannot keep it.

        Each write deep-copies and re-derives the whole parish, so it costs
        time in the parish's size (small at the default 100 Families, a
        noticeable delay per Member on a parish of thousands). That cost is
        accepted for pk-local: it keeps a refused write from changing anything.
        """
        with self._write_lock:
            if identifier not in self.view().member_by_id:
                raise _Reply(404)
            if self.record is None:
                raise _Reply(400)
            edits = self.configuration.edits
            if len(edits) >= MAXIMUM_EDITS:
                LOGGER.warning(
                    "fake-parishsoft refused a contact write: its %s edits are "
                    "used up; run 'fake-parishsoft undo' or 'fake-parishsoft "
                    "clear' to free some",
                    MAXIMUM_EDITS,
                )
                raise _Reply(503)
            parish = copy.deepcopy(self.parish)
            try:
                edit = contact_edit(identifier, body, parish)
                apply_edit(parish, edit)
            except EditError:
                raise _Reply(400) from None
            rederive(parish)
            edits = (*edits, edit)
            try:
                self.record(list(edits))
            except OSError:
                LOGGER.warning("fake-parishsoft could not record a contact write")
                raise _Reply(503) from None
            self.configuration = replace(self.configuration, edits=edits)
            self.parish = parish
            self.views = self._views(parish)
        LOGGER.info("fake-parishsoft recorded a contact write: Member %s", identifier)


class _Handler(BaseHTTPRequestHandler):
    """Translate HTTP to ``FakeParishSoft.handle``; nothing else is served."""

    protocol_version = "HTTP/1.1"
    server_version = "FakeParishSoft/1"
    sys_version = ""

    def log_message(self, format, *args):
        """Keep request logging out of stderr; debug logging shows it."""
        LOGGER.debug("fake-parishsoft %s", format % args)

    def _answer(self, method):
        """Read a bounded body, dispatch, and always send a Content-Length."""
        body = None
        length = self.headers.get("Content-Length")
        if length is not None:
            try:
                size = int(length)
            except ValueError:
                size = -1
            if not 0 <= size <= MAXIMUM_BODY_BYTES:
                # The body was not consumed, so the connection cannot be reused.
                self.close_connection = True
                return self._send(400, b"")
            raw = self.rfile.read(size) if size else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError):
                self.close_connection = True
                return self._send(400, b"")
        elif method == "POST":
            body = {}
        status, payload = self.server.fake.handle(
            method, self.path, body, dict(self.headers)
        )
        self._send(status, payload)

    def _send(self, status, payload):
        self.send_response(status)
        if payload:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self):
        self._answer("GET")

    def do_POST(self):
        self._answer("POST")

    def do_PUT(self):
        """The one write, the Member contact PUT; every other path refuses it."""
        self._answer("PUT")

    def _refuse(self):
        """Every other method is refused; the fake has no other write surface."""
        self._send(405, b"")

    do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _refuse


def file_recorder(path):
    """``record(edits)`` for the fake's own configuration file (#1884).

    The document is read once, here, and each call writes it back with the
    new edits list. The write is in place, not a rename: the file is the
    service's one bind mount, which a rename cannot replace. It is fsynced
    before the PUT is answered, so an answered write survives a restart.
    """
    path = Path(path)
    document = json.loads(path.read_text(encoding="utf-8"))

    def record(edits):
        """Write the document with ``edits`` back to the file, in place."""
        data = (json.dumps({**document, "edits": edits}, indent=2) + "\n").encode()
        with path.open("r+b") as stream:
            stream.write(data)
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())

    return record


def start_server(fake, *, host="127.0.0.1", port=0):
    """Bind a threaded server for ``fake``; the caller runs ``serve_forever``."""
    if not isinstance(fake, FakeParishSoft):
        raise TypeError("A FakeParishSoft is required.")
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.fake = fake
    return server


def base_url(server):
    """The base URL clients use for a bound server (handy for tests)."""
    host, port = server.server_address[:2]
    return f"http://{host}:{port}{BASE_PATH.rstrip('/')}"


def execute_fake_parishsoft(args):
    """Console entry: refuse outside LOCAL before binding, then serve forever.

    The profile is the admitted deployment configuration's, resolved exactly
    as every other service resolves it (``--config`` file, the
    ``PARISHKIT_STEWARDSHIP_PROFILE`` environment, an explicit ``--profile``
    override); anything but a valid LOCAL deployment is refused before a
    socket is bound. The fake's own configuration file path is explicit
    (``--fake-config``) because it is the service's only mount. Refusals
    print a generic message: the inputs may hold paths the operator did not
    mean to show.
    """
    from parishkit.stewardship.observability import configure_logging

    configure_logging()
    try:
        deployment = load_deployment(
            Path(args.config) if args.config is not None else None,
            overrides=(
                {"PARISHKIT_STEWARDSHIP_PROFILE": args.profile}
                if args.profile is not None
                else None
            ),
        )
        local = deployment.profile is DeploymentProfile.LOCAL
    except (ConfigError, OSError):
        local = False
    if not local:
        print(
            "ERROR: the fake ParishSoft service runs only in the local profile",
            file=sys.stderr,
        )
        return 2
    if args.fake_config is None:
        print("ERROR: fake-parishsoft requires --fake-config", file=sys.stderr)
        return 2
    try:
        configuration = FakeConfiguration.read(args.fake_config)
        port = DEFAULT_PORT if args.port is None else _int(args.port, low=1, high=65535)
        fake = FakeParishSoft(configuration, record=file_recorder(args.fake_config))
    except (OSError, ValueError, _Reply):
        print(
            "ERROR: the fake ParishSoft configuration is unreadable or invalid",
            file=sys.stderr,
        )
        return 2
    server = start_server(fake, host=DEFAULT_BIND, port=port)
    LOGGER.info(
        "fake ParishSoft serving %s Families on port %s", configuration.families, port
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
