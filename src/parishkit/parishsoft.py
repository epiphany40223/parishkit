"""ParishSoft API and reusable data helper functions.

Upstream API docs are hard to find and are not linked from most public
ParishSoft pages. Preserve both documentation URLs seen during migration from
the old Epiphany ``ParishSoftv2.py`` helper:

- Current docs/API host:
  https://ps-fs-external-api-prod.azurewebsites.net/index.html
- Older, still relevant docs/API host:
  https://fsapi.parishsoft.app/index.html
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from parishkit.config import ConfigError
from parishkit.files import atomic_write_text
from parishkit.retry import RetryError, RetryPolicy, TransientRetryError, retry_call

DEFAULT_API_BASE_URL = "https://ps-fs-external-api-prod.azurewebsites.net/api/v2"
LOGGER = logging.getLogger(__name__)
# Optional observer of a long load: called as ``progress(collection, count)``
# after each collection finishes, and once per ministry roster with that
# roster's row count. Callers that pass nothing see no behavior change.
ProgressCallback = Callable[[str, int], None]
# The collections whose records name the ParishSoft organization they belong
# to (#1554), by endpoint: the field and the collection name a load reports.
# A key that reaches several organizations may return other organizations'
# records; those are dropped and counted (``_own_organization``). Members are
# kept on ``organizationID``, never ``ownerOrganizationID`` or
# ``registeredOrganizationID``: on a real key ``organizationID`` matched the
# requested organization on every Member, while the other two legitimately
# name other parishes for some of the parish's own Members (#1554, probe of
# 2026-10-17). That ``organizationID`` names the organization a Member was
# returned for under a key that reaches several is an assumption a
# single-organization key cannot confirm. Families carry no such field (their
# ``registeredOrganizationID`` is where they are registered, not whose records
# they are) and rely on the request's organization scope alone.
ORGANIZATION_FIELDS = {
    "members/search": ("organizationID", "members"),
    "ministry/type/list": ("organizationId", "ministry_types"),
    "members/workgroup/lookup/list": ("ownerOrganizationId", "member_workgroups"),
    "families/workgroup/list": ("ownerOrganizationID", "family_workgroups"),
    "offering/pledge/list": ("organizationID", "pledges"),
    "offering/contributiondetail/list": ("organizationId", "contributions"),
}
# The paged endpoints that answer with a bare list whose every row carries the
# whole collection's row count, and that field. The Member contact list gives
# no total at all; every other paged endpoint gives it in ``pagingInfo``.
ROW_TOTAL_FIELDS = {
    "families/search": "totalResults",
    "members/search": "recordCount",
    "families/workgroup/list": "recordCount",
}
# The paged collections whose records have an ID of their own, and that field.
# Stewardship's strict client relies on the same IDs. The other paged
# endpoints are rosters, which may hold one person more than once (#4157).
UNIQUE_IDS = {
    "families/search": "familyDUID",
    "members/search": "memberDUID",
    "members/contact/list": "memberDUID",
    "families/workgroup/list": "workgroupDUID",
    "members/workgroup/lookup/list": "id",
    "ministry/type/list": "id",
    "offering/pledge/list": "pledgeID",
    "offering/contributiondetail/list": "contributionID",
}
# The rows to ask for on each page: the size that Stewardship uses.
PAGE_SIZE = 500
# The most pages one read may take. It ends a read that would never end, such
# as one from a server that ignores the page number, always as an error.
MAXIMUM_PAGES = 2000
# Reads of one collection that changes while it is read (#2910): up to three
# more, after pauses of 2, 5 and 10 seconds.
REREAD_POLICY = RetryPolicy(attempts=4, initial_delay=2.0, backoff=2.5, max_delay=10.0)
# The most rereads one client makes in all, so that ParishSoft being edited
# all the time cannot hold up a scheduled tool.
MAXIMUM_REREADS = 10
# Every v2 operation ParishKit calls, as (method, path below the base URL),
# with each path parameter written as ``{}``. The API watch tool
# (``pk-parishsoft-api-watch``, #2088) lists changes to these
# operations, and to the schemas they reference, first. A test checks that
# every endpoint this module calls is listed with its method, and that the
# list matches the Stewardship HTTP worker's allowlist, so add new calls
# here too. The last three are Stewardship's: the contribution summary it
# takes Registration dates from (#3306), its Member read and its Census
# contact write, which go through its HTTP worker rather than this module.
PARISHKIT_V2_OPERATIONS = frozenset(
    {
        ("POST", "organizations/search"),
        ("POST", "families/search"),
        ("GET", "families/group/lookup/list"),
        ("GET", "families/workgroup/list"),
        ("GET", "families/workgroup/{}/list"),
        ("POST", "members/search"),
        ("POST", "members/contact/list"),
        ("GET", "members/workgroup/lookup/list"),
        ("GET", "members/workgroup/{}/list"),
        ("GET", "ministry/type/list"),
        ("GET", "ministry/{}/minister/list"),
        ("GET", "offering/{}/funds"),
        ("GET", "offering/pledge/list"),
        ("GET", "offering/contributiondetail/list"),
        ("POST", "offering/{}/contribution/summary/list"),
        ("GET", "members/{}"),
        ("PUT", "members/{}/contact"),
    }
)


class ParishSoftAPIError(RuntimeError):
    """Raised when the ParishSoft API returns a non-success HTTP status.

    Carries the originating status code, endpoint, and raw response body so
    callers can inspect or log the failure without re-issuing the request.
    """

    def __init__(self, status_code: int, endpoint: str, response_text: str):
        """Store request failure details and build a human-readable message."""
        self.status_code = status_code
        self.endpoint = endpoint
        self.response_text = response_text
        detail = response_text[:500] if response_text else ""
        message = f"ParishSoft API error on {endpoint}: HTTP {status_code}"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


def parse_cache_limit(cache_limit: str | int | float | None) -> float | None:
    """Normalize a cache freshness limit into seconds.

    Accepts either a numeric count of seconds or a duration string with a
    single trailing unit suffix (``s``, ``m``, ``h``, ``d``), such as ``15m``
    or ``2d``. ``None`` or an empty/blank value means "no limit" and returns
    ``None``. ``bool`` is rejected explicitly because it is a subtype of
    ``int`` but is never a meaningful duration. Raises ConfigError for
    negative numbers or malformed strings.
    """
    if cache_limit in (None, ""):
        return None
    if isinstance(cache_limit, bool):
        raise ConfigError("cache limit must be a duration string or seconds")
    if isinstance(cache_limit, int | float):
        if cache_limit < 0:
            raise ConfigError("cache limit must be non-negative")
        return float(cache_limit)
    if not isinstance(cache_limit, str):
        raise ConfigError("cache limit must be a duration string or seconds")
    value = cache_limit.strip()
    if not value:
        return None
    unit = value[-1]
    number = value[:-1]
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if unit not in multipliers or not number.isdigit():
        raise ConfigError("cache limit must look like 24s, 15m, 7h, or 2d")
    return float(int(number) * multipliers[unit])


@dataclass(frozen=True)
class ParishSoftConfig:
    """Immutable connection and caching settings for a ParishSoftClient.

    Bundles the API key, on-disk cache location, request timeout, and the
    optional expected organization name used to guard against pointing at the
    wrong ParishSoft tenant. Set cache_enabled=False for coherent reads that
    must neither reuse cached responses nor leave private response files.
    """

    # Never in a repr: a future %r or a traceback formatter that dumps local
    # variables must not print the key.
    api_key: str = dataclass_field(repr=False)
    cache_dir: Path
    expected_organization: str | None = None
    cache_limit: float | None = None
    # The organization to load when the key reaches several (#1554); None
    # keeps the historical rule that the key must reach exactly one.
    organization_id: int | None = None
    api_base_url: str = DEFAULT_API_BASE_URL
    timeout: float = 30.0
    cache_enabled: bool = True

    def __post_init__(self) -> None:
        """Validate field types and value ranges, raising ConfigError on bad input."""
        if not isinstance(self.api_key, str) or not self.api_key:
            raise ConfigError("ParishSoft api_key is required")
        if not isinstance(self.cache_dir, Path):
            raise ConfigError("ParishSoft cache_dir must be a pathlib.Path")
        if self.expected_organization is not None and not isinstance(
            self.expected_organization, str
        ):
            raise ConfigError("ParishSoft expected_organization must be a string")
        if self.organization_id is not None and (
            type(self.organization_id) is not int
            or not 1 <= self.organization_id < 2**31
        ):
            raise ConfigError("ParishSoft organization_id must be a positive integer")
        if not isinstance(self.api_base_url, str):
            raise ConfigError("ParishSoft api_base_url must be a string")
        if not isinstance(self.timeout, int | float) or isinstance(self.timeout, bool):
            raise ConfigError("ParishSoft timeout must be a number")
        if self.timeout <= 0:
            raise ConfigError("ParishSoft timeout must be positive")
        if type(self.cache_enabled) is not bool:
            raise ConfigError("ParishSoft cache_enabled must be boolean")


class ParishSoftClient:
    """HTTP client for the ParishSoft external API with on-disk response caching.

    Wraps a requests Session preconfigured with the API key header, applies a
    retry policy to transient failures, and transparently caches GET/POST
    responses under the configured cache directory.
    """

    # Rereads of changing collections so far (``MAXIMUM_REREADS``).
    _rereads = 0

    def __init__(
        self,
        config: ParishSoftConfig,
        *,
        session: requests.Session | None = None,
        retry_policy: RetryPolicy | None = None,
    ) -> None:
        """Configure the session, retry policy, and private cache directory.

        A caller-supplied session or retry policy may be injected (useful for
        testing); otherwise sensible defaults are created. The cache directory
        is created if caching is enabled and locked down to owner-only (0o700)
        because cached responses can contain personal contact information.
        """
        self.config = config
        self.session = session or requests.Session()
        self.session.headers.update({"x-api-key": config.api_key})
        self.retry_policy = retry_policy or RetryPolicy(attempts=3, initial_delay=0.2)
        self._organization_id: int | None = None
        # Set by validate_organization (#1554): how many organizations the key
        # reaches, how many records of other organizations each collection
        # dropped, the Members kept (None until Members are read; only their
        # contact rows are kept) and the Families the dropped Members named.
        self.organizations_reached: int | None = None
        self.other_organization_skipped: dict[str, int] = {}
        self.kept_members: set[int] | None = None
        self.other_organization_families: set[int] = set()
        # Loaded Families left with no Members of this organization; the
        # Stewardship loader counts them for its evidence.
        self.families_without_members = 0
        if self.config.cache_enabled:
            self.config.cache_dir.mkdir(parents=True, exist_ok=True)
            self.config.cache_dir.chmod(0o700)

    def validate_organization(self) -> int:
        """Confirm which organization the API key loads and return its ID.

        A key that reaches exactly one organization loads it, as before. A
        key that reaches several (#1554) loads only the one selected by
        ``organization_id`` or, without it, by a unique
        ``expected_organization`` report-name match; with neither, it is
        refused with a message saying how to select one. Raises ConfigError
        when the key reaches no organization, does not reach the selected
        one, or ``expected_organization`` does not match the loaded
        organization's report name. This guards against accidentally
        operating on the wrong ParishSoft tenant.
        """
        LOGGER.info("Validating ParishSoft organization")
        organizations = self.post_uncached("organizations/search", {})
        organization = select_organization(
            organizations,
            organization_id=self.config.organization_id,
            report_name=self.config.expected_organization,
        )
        name = organization.get("organizationReportName")
        if (
            self.config.expected_organization
            and name != self.config.expected_organization
        ):
            raise ConfigError(
                "unexpected ParishSoft organization: "
                f"{name!r} (expected {self.config.expected_organization!r})"
            )
        LOGGER.info(
            "Validated ParishSoft organization %s (%s)",
            name,
            organization["organizationID"],
        )
        if len(organizations) > 1:
            # A count only: other organizations' IDs and names are not logged.
            LOGGER.info(
                "The ParishSoft key reaches %s organizations; loading only this one",
                len(organizations),
            )
        self._organization_id = int(organization["organizationID"])
        self.organizations_reached = len(organizations)
        self.other_organization_skipped = {}
        self.kept_members = None
        self.other_organization_families = set()
        self.families_without_members = 0
        return self._organization_id

    def _own_organization(
        self, endpoint: str, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Drop other organizations' records when the key reaches several (#1554).

        A key that reaches only the loaded organization is answered for that
        organization alone, so its collections are returned unchanged, exactly
        as before. Otherwise each record of a collection in
        ``ORGANIZATION_FIELDS`` is kept only when its organization field is
        the loaded organization, and the others are counted per collection
        in ``other_organization_skipped`` (counts only). Member contact rows
        are kept only for the Members kept (so Members must be read first);
        a kept row must name the loaded organization as its owner. A record
        whose field is missing or not a positive integer fails the load: it
        cannot be proved to belong to the parish. The callers filter before
        anything is cached, so no other organization's record is ever
        written to the cache.
        """
        if (self.organizations_reached or 0) < 2:
            return rows
        organization = self._organization_id
        if endpoint == "members/contact/list":
            if self.kept_members is None:
                raise ConfigError(
                    "ParishSoft Member contact rows must be read after the Members"
                )
            kept = []
            for row in rows:
                if row.get("memberDUID") not in self.kept_members:
                    self._skipped("member_contactinfos")
                    continue
                # Real contact rows' owner is the loaded organization; one
                # naming another is unexpected, so it fails the load.
                if _record_organization(row, "ownerOrganizationID") != organization:
                    raise ConfigError(
                        "a ParishSoft Member contact row belongs to another "
                        "organization"
                    )
                kept.append(row)
            return kept
        if endpoint not in ORGANIZATION_FIELDS:
            return rows
        field, collection = ORGANIZATION_FIELDS[endpoint]
        kept = []
        for row in rows:
            if _record_organization(row, field) == organization:
                kept.append(row)
                continue
            self._skipped(collection)
            if endpoint == "members/search":
                self.other_organization_families.add(row.get("familyDUID"))
        if endpoint == "members/search":
            self.kept_members = {row.get("memberDUID") for row in kept}
        return kept

    def _skipped(self, collection: str) -> None:
        """Count one record of another organization dropped from ``collection``."""
        counts = self.other_organization_skipped
        counts[collection] = counts.get(collection, 0) + 1

    def get(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        """Send a GET request, returning cached data when a fresh copy exists.

        On a cache miss the response is fetched, parsed as JSON (an empty body
        is treated as an empty list), stored in the cache, and returned.
        """
        cached = self._load_cache(endpoint, params)
        if cached is not None:
            return cached
        data = self.get_uncached(endpoint, params)
        self._save_cache(endpoint, params, data)
        return data

    def get_uncached(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        """Read current provider state without consulting or populating the cache."""
        url = self._url(endpoint)
        LOGGER.debug("Fetching ParishSoft GET %s", endpoint)
        response = self._request(
            lambda: self.session.get(url, params=params, timeout=self.config.timeout)
        )
        # An empty response body is normalized to [] so callers always get JSON.
        return _response_json(response, endpoint)

    def post(self, endpoint: str, payload: dict[str, Any] | None = None) -> Any:
        """Send a POST request, returning cached data when a fresh copy exists.

        Used for ParishSoft "search" style endpoints that are read-only despite
        using POST; the payload participates in the cache key.
        """
        cached = self._load_cache(endpoint, payload)
        if cached is not None:
            return cached
        LOGGER.debug("Fetching ParishSoft POST %s", endpoint)
        data = self.post_uncached(endpoint, payload)
        self._save_cache(endpoint, payload, data)
        return data

    def post_uncached(
        self, endpoint: str, payload: dict[str, Any] | None = None
    ) -> Any:
        """POST without cache semantics, for future mutation-style API calls."""

        url = self._url(endpoint)
        response = self._request(
            lambda: self.session.post(
                url, json=payload or {}, timeout=self.config.timeout
            )
        )
        return _response_json(response, endpoint)

    def get_paginated(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        *,
        limit_name: str = "PageSize",
        limit: int = PAGE_SIZE,
        offset_name: str = "PageNumber",
    ) -> list[dict[str, Any]]:
        """Fetch every page of a GET endpoint and return the combined items.

        ``offset_name`` is the field that takes the page number, from 1.
        Every paged GET endpoint uses the default names; ParishSoft ignores
        a size sent by another name and uses one of its own (#2729).
        ``_scan`` says when the last page has been read.
        """
        return self._read_collection(
            "GET",
            endpoint,
            {**(params or {}), limit_name: limit},
            lambda values: self.session.get(
                self._url(endpoint), params=values, timeout=self.config.timeout
            ),
            offset_name,
        )

    def post_paginated(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        *,
        limit_name: str = "Limit",
        limit: int = PAGE_SIZE,
        offset_name: str = "Offset",
    ) -> list[dict[str, Any]]:
        """Fetch every page of a POST endpoint and return the combined items.

        Mirrors get_paginated but carries pagination fields in the JSON body
        instead of the query string. The POST endpoints each name their
        fields differently; the defaults are the Member contact list's own.
        Its ``Offset`` takes a page number too, despite its name.
        """
        return self._read_collection(
            "POST",
            endpoint,
            {**(payload or {}), limit_name: limit},
            lambda values: self.session.post(
                self._url(endpoint), json=values, timeout=self.config.timeout
            ),
            offset_name,
        )

    def _read_collection(
        self,
        method: str,
        endpoint: str,
        parameters: dict[str, Any],
        send: Callable[[dict[str, Any]], requests.Response],
        offset_name: str,
    ) -> list[dict[str, Any]]:
        """Return one whole paged collection, from the cache or ParishSoft.

        The cache key holds the page size and a fixed word for the page
        number, so the whole result caches under a single stable key.
        """
        cache_key = {**parameters, offset_name: "page"}
        items = self._load_cache(endpoint, cache_key)
        if items is not None:
            return self._own_organization(endpoint, items)
        items = self._read_stable(
            endpoint,
            lambda: self._scan(method, endpoint, parameters, send, offset_name),
        )
        items = self._own_organization(endpoint, items)
        self._save_cache(endpoint, cache_key, items)
        return items

    def _read_stable(
        self, endpoint: str, scan: Callable[[], tuple[list[dict[str, Any]], int]]
    ) -> list[dict[str, Any]]:
        """Return the rows of one ``scan`` that is shown to be whole.

        A collection that changed while its pages were read is read again
        from its first page after a pause (``REREAD_POLICY``), and its rows
        are never merged with an earlier read's. A roster that holds someone
        on two pages is accepted once two reads in turn return the same rows:
        such a repeat can be a genuine double (#4157) or a row that moved.
        Their order may differ, as ParishSoft settles no order for rows that
        tie.

        A collection that never holds still, or a run that has used up
        ``MAXIMUM_REREADS``, fails with ParishSoftAPIError: a partial list
        must not reach a tool that would then remove the missing people from
        a group.
        """
        doubled: list[str] | None = None
        errors: list[_UnstableCollection] = []
        for attempt in range(REREAD_POLICY.attempts):
            if attempt:
                _pause(REREAD_POLICY.delay_for_attempt(attempt - 1))
            try:
                items, repeats = scan()
                if not repeats:
                    return items
                # Every row whole, each as often as it came, in any order.
                found = sorted(json.dumps(row, sort_keys=True) for row in items)
                if found == doubled:
                    return items
                first, doubled = doubled is None, found
                if first:
                    # Only confirms the repeat, so it uses up no reread.
                    continue
                raise _UnstableCollection(
                    endpoint, f"{len(items)} rows, not the same as in the read before"
                )
            except _UnstableCollection as exc:
                errors.append(exc)
            if self._rereads >= MAXIMUM_REREADS:
                break
            self._rereads += 1
        raise ParishSoftAPIError(200, endpoint, _unstable_reason(errors))

    def _scan(
        self,
        method: str,
        endpoint: str,
        parameters: dict[str, Any],
        send: Callable[[dict[str, Any]], requests.Response],
        offset_name: str,
    ) -> tuple[list[dict[str, Any]], int]:
        """Read a collection's pages once, to its proven end (#2729).

        Returns the rows and how many of them name someone already seen on
        an earlier page, which only a roster may do.

        The page size is a request, not a promise: ParishSoft may ignore it
        or cap it, so the number of rows on a page never ends the read. An
        envelope's last page ends it only when its total has been received;
        anything else is read until a page is empty.

        ParishSoft pages by position, so a row that moves while the pages
        are read can push another onto a page already read, or be skipped
        itself (#2910). A total that changes or that the rows do not match
        shows that, and so does a unique ID seen on an earlier page. One
        answer cannot have moved against itself, so a repeat within a page
        is no sign of it.

        A row without the unique ID of its list is an error at once, as no
        loader can use it. A roster's row without a person is kept, as the
        loaders do: it is linked to nobody.
        """
        fields, unique = _row_identity(endpoint)
        items: list[dict[str, Any]] = []
        seen: set[Any] = set()
        expected: int | None = None
        repeats = 0
        for page in range(1, MAXIMUM_PAGES + 1):
            # Bind the values as a default argument so each retry sends this
            # iteration's page rather than the loop's final one.
            response = self._request(
                lambda values={**parameters, offset_name: page}: send(values)
            )
            rows, total, number, pages = _extract_page(
                _response_json(response, endpoint), endpoint
            )
            items.extend(rows)
            LOGGER.debug(
                "Fetched ParishSoft %s page for %s: %s items (%s total)",
                method,
                endpoint,
                len(rows),
                len(items),
            )
            unnamed = sum(row.get(fields[0]) is None for row in rows) if unique else 0
            if unnamed:
                raise ParishSoftAPIError(
                    200,
                    endpoint,
                    f"{unnamed} of the {len(rows)} rows on page {page} have no "
                    f"{fields[0]}; trying again will not help",
                )
            if total == 0 and not items:
                # An empty collection may call its only page number 0.
                return items, 0
            if number not in (None, page):
                raise _UnstableCollection(
                    endpoint,
                    f"page {number} came back for page {page}, "
                    f"with {len(items)} rows so far of {_total(total)}",
                    lasting=True,
                )
            if None not in (expected, total) and total != expected:
                raise _UnstableCollection(
                    endpoint,
                    f"its total went from {expected} to {total} rows, "
                    f"with {len(items)} rows so far",
                )
            expected = expected if total is None else total
            identities = [
                next((row[field] for field in fields if field in row), None)
                for row in rows
            ]
            repeated = sum(identity in seen for identity in identities)
            if unique and repeated:
                raise _UnstableCollection(
                    endpoint,
                    f"{repeated} rows of page {page} had already come on an earlier "
                    f"page, with {len(items)} rows so far of {_total(expected)}",
                )
            repeats += repeated
            seen.update(identities)
            last = pages is not None and page >= pages and len(items) == expected
            if not rows or last or (expected is not None and len(items) > expected):
                break
        else:
            raise ParishSoftAPIError(
                200,
                endpoint,
                f"the list did not end after {MAXIMUM_PAGES} pages and "
                f"{len(items)} rows, of {_total(expected)}; "
                "trying again will not help",
            )
        if expected is not None and len(items) != expected:
            raise _UnstableCollection(
                endpoint,
                f"{len(items)} rows came back of {_total(expected)}",
                lasting=True,
            )
        return items, repeats

    def _request(self, func: Any) -> requests.Response:
        """Execute an HTTP call with retries and uniform error handling.

        ``func`` is a zero-argument callable returning a requests Response.
        Retryable statuses (429 plus 5xx gateway/timeout codes) are raised as
        transient errors so the retry policy can re-attempt them; other
        non-2xx statuses raise ParishSoftAPIError immediately. If retries are
        exhausted on a transient error, it is converted into a regular
        ParishSoftAPIError so callers see a single exception type.
        """

        def call() -> requests.Response:
            """Issue one attempt and translate the HTTP status into exceptions."""
            try:
                response = func()
            except requests.RequestException as exc:
                LOGGER.warning("ParishSoft API request failed: %s", exc)
                raise
            # 429 and these 5xx codes are worth retrying; signal transience so
            # retry_call backs off and tries again.
            if response.status_code in {429, 500, 502, 503, 504}:
                LOGGER.warning(
                    "ParishSoft API request failed for %s with HTTP %s",
                    response.url,
                    response.status_code,
                )
                raise _TransientParishSoftAPIError(
                    response.status_code,
                    response.url,
                    response.text,
                    f"transient ParishSoft HTTP {response.status_code}",
                )
            if not 200 <= response.status_code <= 299:
                LOGGER.warning(
                    "ParishSoft API request failed for %s with HTTP %s",
                    response.url,
                    response.status_code,
                )
                raise ParishSoftAPIError(
                    response.status_code, response.url, response.text
                )
            return response

        try:
            return retry_call(call, policy=self.retry_policy)
        except RetryError as exc:
            # Retries exhausted: surface a transient HTTP failure as the public
            # ParishSoftAPIError type instead of leaking the internal one.
            if isinstance(exc.last_exception, _TransientParishSoftAPIError):
                raise ParishSoftAPIError(
                    exc.last_exception.status_code,
                    exc.last_exception.endpoint,
                    exc.last_exception.response_text,
                ) from exc
            raise

    def _url(self, endpoint: str) -> str:
        """Join the configured base URL with an endpoint, avoiding double slashes."""
        return f"{self.config.api_base_url.rstrip('/')}/{endpoint.lstrip('/')}"

    def _cache_path(self, endpoint: str, params: dict[str, Any] | None) -> Path:
        """Return the cache file path for a request, derived from tenant + request.

        The prefix includes a non-secret fingerprint of the API key/base URL
        plus the validated organization ID when known, so one deployment cannot
        reuse another tenant's cached ParishSoft data. Params are sorted and
        URL-encoded into the filename so identical requests map to one file.
        """
        suffix = ""
        if params:
            suffix = "-" + urlencode(sorted(params.items()), doseq=True)
        name = f"cache-v2-{self._cache_scope()}-{endpoint}{suffix}.json".replace(
            "/", "-"
        )
        return self.config.cache_dir / name

    def _cache_scope(self) -> str:
        """Return a stable, non-secret cache namespace for this client."""
        fingerprint_source = f"{self.config.api_base_url}\0{self.config.api_key}"
        fingerprint = hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()[
            :16
        ]
        organization = (
            f"org-{self._organization_id}"
            if self._organization_id is not None
            else "org-unvalidated"
        )
        return f"{fingerprint}-{organization}"

    def _load_cache(self, endpoint: str, params: dict[str, Any] | None) -> Any | None:
        """Return cached response data, or None if absent or stale.

        When ``cache_limit`` is set, a file whose modification time predates
        the limit window is treated as a miss so callers re-fetch fresh data.
        """
        if not self.config.cache_enabled:
            return None
        cache_path = self._cache_path(endpoint, params)
        if not cache_path.exists():
            LOGGER.debug("ParishSoft cache miss for %s", endpoint)
            return None
        if self.config.cache_limit is not None:
            oldest = time.time() - self.config.cache_limit
            if cache_path.stat().st_mtime < oldest:
                LOGGER.debug("ParishSoft cache stale for %s", endpoint)
                return None
        LOGGER.debug("ParishSoft cache hit for %s", endpoint)
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            LOGGER.warning(
                "Ignoring invalid ParishSoft cache file %s for %s",
                cache_path,
                endpoint,
            )
            return None

    def _save_cache(
        self, endpoint: str, params: dict[str, Any] | None, data: Any
    ) -> None:
        """Write response data to the cache as pretty, key-sorted JSON.

        Uses an atomic write so a partial file is never left behind, and sorts
        keys so cached files are stable and diff-friendly.
        """
        if not self.config.cache_enabled:
            return
        cache_path = self._cache_path(endpoint, params)
        LOGGER.debug("Writing ParishSoft cache for %s", endpoint)
        atomic_write_text(
            cache_path,
            json.dumps(data, sort_keys=True, indent=2),
        )


def _record_organization(row: Any, field: str) -> int:
    """A record's organization ID, refusing a missing or malformed one (#1554)."""
    value = row.get(field) if isinstance(row, dict) else None
    if type(value) is not int or not 1 <= value < 2**31:
        raise ConfigError("a ParishSoft record has no valid organization ID")
    return value


def select_organization(
    organizations: Any,
    *,
    organization_id: int | None = None,
    report_name: str | None = None,
) -> dict[str, Any]:
    """Pick the organization a non-Stewardship load reads from ``organizations``.

    ``organizations`` is the ``organizations/search`` answer. With
    ``organization_id`` it is the one record with that ID; otherwise a lone
    record, or among several the one record whose report name is
    ``report_name`` (#1554). Anything else raises ConfigError, never a
    guess: a key that reaches several organizations with no selection names
    how many it reaches (a count only) and the setting that selects one.
    """
    if not isinstance(organizations, list) or not all(
        isinstance(row, dict) for row in organizations
    ):
        raise ConfigError("the ParishSoft organization response is invalid")
    if organization_id is not None:
        matches = [
            row for row in organizations if row.get("organizationID") == organization_id
        ]
        if len(matches) != 1:
            raise ConfigError(
                f"the ParishSoft key does not reach organization {organization_id}"
            )
        return matches[0]
    if len(organizations) == 1:
        return organizations[0]
    if not organizations:
        raise ConfigError("expected one ParishSoft organization, got 0")
    if report_name:
        matches = [
            row
            for row in organizations
            if row.get("organizationReportName") == report_name
        ]
        if len(matches) == 1:
            return matches[0]
    raise ConfigError(
        f"the ParishSoft key reaches {len(organizations)} organizations; set "
        "parishsoft.organization_id (or --ps-organization-id) to the one to load"
    )


class _TransientParishSoftAPIError(TransientRetryError):
    """Internal retryable error carrying the failed response details.

    Subclasses TransientRetryError so the retry policy will re-attempt the
    request; on exhaustion the details are repackaged as a ParishSoftAPIError.
    """

    def __init__(
        self,
        status_code: int,
        endpoint: str,
        response_text: str,
        message: str,
    ):
        """Store response details alongside the retry message."""
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint
        self.response_text = response_text


def _response_json(response: requests.Response, endpoint: str) -> Any:
    """Parse a ParishSoft JSON response or raise the public API error type."""
    if not response.text:
        return []
    try:
        return response.json()
    except ValueError as exc:
        raise ParishSoftAPIError(
            response.status_code,
            endpoint,
            f"invalid JSON response from ParishSoft: {exc}",
        ) from exc


class _UnstableCollection(Exception):
    """Internal: a paged read may have missed rows; a fresh one may not.

    ``detail`` holds counts only, never a record. ``lasting`` marks a fault
    that is ParishSoft's answer rather than a change when it comes back the
    same. ``_read_stable`` turns these into one ParishSoftAPIError.
    """

    def __init__(self, endpoint: str, detail: str, *, lasting: bool = False):
        """Keep why this read is not used, and log it."""
        LOGGER.warning("ParishSoft %s was not read whole: %s", endpoint, detail)
        super().__init__(detail)
        self.lasting = lasting


def _unstable_reason(errors: list[_UnstableCollection]) -> str:
    """Tell the operator why no read was whole, and whether to try again."""
    last = errors[-1]
    same = {str(error) for error in errors} == {str(last)}
    if last.lasting and same and len(errors) > 1:
        return (
            f"the list cannot be read whole: {last}, the same in each of "
            f"{len(errors)} reads; trying again will not help"
        )
    return (
        "the list probably changed while it was being read: in the last of "
        f"{len(errors)} unusable reads, {last}; try again later"
    )


def _total(total: int | None) -> str:
    """A collection's total in words, for an error."""
    return "an unknown total" if total is None else f"a total of {total}"


def _pause(seconds: float) -> None:
    """Wait before a reread; a seam so tests never sleep."""
    time.sleep(seconds)


def _row_identity(endpoint: str) -> tuple[tuple[str, ...], bool]:
    """The fields that may name a row's record, and whether it is unique."""
    if endpoint in UNIQUE_IDS:
        return (UNIQUE_IDS[endpoint],), True
    # Every other paged endpoint is a roster, which the loaders read by
    # either name. Its person stands for the row: someone who moved with an
    # edit has a different row on the two pages.
    if endpoint.startswith("families/"):
        return ("familyId", "familyDUID"), False
    return ("memberId", "memberDUID"), False


def _extract_page(
    data: Any, endpoint: str
) -> tuple[list[dict[str, Any]], int | None, int | None, int | None]:
    """Return one page's rows, collection total, page number and page count.

    Handles the two shapes ParishSoft returns: a bare list, whose rows carry
    the total on the ``ROW_TOTAL_FIELDS`` endpoints, or an envelope dict with
    a ``data`` list plus ``pagingInfo``. A number the page does not give is
    None. Any other shape raises ParishSoftAPIError.
    """
    if isinstance(data, list):
        field = ROW_TOTAL_FIELDS.get(endpoint)
        return data, _count(data[0].get(field)) if data and field else None, None, None
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        paging = data.get("pagingInfo") or {}
        names = ("totalRecords", "pageNumber", "totalPages")
        total, number, pages = (_count(paging.get(name)) for name in names)
        return data["data"], total, number, pages
    raise ParishSoftAPIError(500, "pagination", f"unexpected page shape: {data!r}")


def _count(value: Any) -> int | None:
    """``value`` when it is a whole number of at least zero, else None."""
    return value if type(value) is int and value >= 0 else None


# A deliberately plain shape check for rosters and the sync tools: a
# dot-separated local part of ordinary address characters, one "@", and a
# domain of letter/digit/hyphen labels ending in a letters-only top-level
# label or an ASCII-encoded internationalized one ("xn--..."). It keeps
# obvious non-addresses (a comma-joined value, which stays one fragment
# because only ";" separates addresses, or a typo such as a doubled
# or trailing dot) away from printed rosters and from Google and Constant
# Contact, where one bad address would fail a whole run (#2389). It is not
# full RFC 5322 validation.
_LOCAL_ATOM = r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+"
_DOMAIN_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_TOP_LABEL = r"(?:[a-z]{2,}|xn--[a-z0-9-]*[a-z0-9])"
_PLAIN_EMAIL = re.compile(
    rf"{_LOCAL_ATOM}(?:\.{_LOCAL_ATOM})*@(?:{_DOMAIN_LABEL}\.)+{_TOP_LABEL}",
    re.IGNORECASE,
)


def normalize_family_email(family: dict[str, Any]) -> None:
    """Lowercase a family's email field and split it into a derived address list.

    ParishSoft stores possibly multiple addresses in one semicolon-delimited
    string. This rewrites the original field in place as the cleaned
    addresses joined by ``"; "`` and adds a derived ``"py eMailAddresses"``
    list (the ``py`` prefix marks fields synthesized by this library). Does
    nothing when no email is present.
    """
    value = family.get("eMailAddress")
    if value:
        addresses = split_email_addresses(value)
        family["eMailAddress"] = "; ".join(addresses)
        family["py eMailAddresses"] = addresses


def normalize_member_email(member: dict[str, Any]) -> None:
    """Lowercase a member's email field and split it into a derived address list.

    Mirrors normalize_family_email for member records, adding a derived
    ``"py emailAddresses"`` list. Does nothing when no email is present.
    """
    value = member.get("emailAddress")
    if value:
        addresses = split_email_addresses(value)
        member["emailAddress"] = "; ".join(addresses)
        member["py emailAddresses"] = addresses


def member_email_addresses(member: Mapping[str, Any]) -> list[str]:
    """Return all email addresses for a member as a cleaned, lowercased list.

    Prefers the pre-split ``"py emailAddresses"`` list when present; otherwise
    falls back to splitting the raw semicolon-delimited ``emailAddress`` field.
    Returns an empty list when the member has no email.
    """
    emails = member.get("py emailAddresses")
    if isinstance(emails, list):
        return split_email_addresses([str(email) for email in emails])
    value = member.get("emailAddress")
    if value:
        return split_email_addresses(value)
    return []


def is_plain_email_address(address: str) -> bool:
    """Return whether ``address`` looks like one plain email address.

    This is the shared shape check behind rosters and the sync tools: one
    ``@``, a dotted domain, and no whitespace, commas, semicolons or angle
    brackets. It is not full RFC validation; it only keeps obvious
    non-addresses (such as a comma-joined value) away from output and APIs.
    """
    return _PLAIN_EMAIL.fullmatch(address) is not None


def member_sync_email_addresses(
    member: Mapping[str, Any],
    log: logging.Logger | None = None,
) -> list[str]:
    """Return every plain email address of a member, for the sync tools.

    Addresses come from ``member_email_addresses`` (lowercased, de-duplicated,
    in field order, so the first entry is the member's primary address).
    Fragments that are not a plain address are dropped and, when ``log`` is
    given, reported as a warning naming the member DUID so the ParishSoft
    record can be fixed; sending them to Google or Constant Contact would only
    fail there (#2389).
    """
    addresses = member_email_addresses(member)
    valid = [address for address in addresses if is_plain_email_address(address)]
    if log is not None and len(valid) != len(addresses):
        log.warning(
            "Skipping invalid ParishSoft email address(es) for member DUID %s: %s",
            member.get("memberDUID"),
            ", ".join(address for address in addresses if address not in valid),
        )
    return valid


def split_email_addresses(value: str | Sequence[str]) -> list[str]:
    """Split, lowercase, de-duplicate, and drop blank email fragments.

    ParishSoft separates several addresses in one field with ``;`` only. A
    value containing ``,`` therefore stays one fragment, which callers treat as
    invalid (Stewardship never sends to it). Fragments are not validated here;
    callers decide what an invalid fragment means. A sequence is treated as
    several such fields.
    """
    items = [value] if isinstance(value, str) else value
    raw_items = [part for item in items for part in item.split(";")]
    addresses: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        email = item.strip().lower()
        if not email or email in seen:
            continue
        seen.add(email)
        addresses.append(email)
    return addresses


def normalize_dates(elements: list[dict[str, Any]], fields: list[str]) -> None:
    """Convert the named date string fields to date objects, in place.

    Each element in ``elements`` has every field in ``fields`` parsed via
    ``_parse_optional_date``. Missing, None, or empty fields are skipped so
    records with absent dates are left untouched.
    """
    for element in elements:
        for field in fields:
            if field not in element or element[field] in (None, ""):
                continue
            try:
                element[field] = _parse_optional_date(element[field])
            except ConfigError as exc:
                identifier = element.get("memberDUID") or element.get(
                    "familyDUID",
                    element.get("id", "unknown"),
                )
                raise ConfigError(
                    f"invalid ParishSoft date in {field} for record {identifier}: {exc}"
                ) from exc


def link_families_and_members(
    families: dict[int, dict[str, Any]],
    members: dict[int, dict[str, Any]],
) -> None:
    """Cross-link families and members via their DUIDs, in place.

    Each member gains a ``"py family"`` back-reference (None if its family is
    not in ``families``), and each family gains a ``"py members"`` list. Family
    lists are reset first so the linking is idempotent across repeated calls.
    """
    for family in families.values():
        family["py members"] = []
    for member in members.values():
        family_duid = int(member["familyDUID"])
        family = families.get(family_duid)
        member["py family"] = family
        if family is not None:
            family["py members"].append(member)


def load_families(client: ParishSoftClient, org_id: int) -> dict[int, dict[str, Any]]:
    """Load ParishSoft family records keyed by DUID."""
    LOGGER.info("Loading ParishSoft families")
    elements = client.post_paginated(
        "families/search",
        {"organizationIDs": [org_id]},
        limit_name="pageSize",
        offset_name="PageNumber",
    )
    normalize_dates(elements, ["dateModified"])
    families = {int(element["familyDUID"]): element for element in elements}
    for family in families.values():
        normalize_family_email(family)
    LOGGER.info("Loaded %s ParishSoft families", len(families))
    return families


def load_members(client: ParishSoftClient, org_id: int) -> dict[int, dict[str, Any]]:
    """Load ParishSoft member records keyed by DUID."""
    LOGGER.info("Loading ParishSoft members")
    elements = client.post_paginated(
        "members/search",
        {"organizationIDs": [org_id]},
        limit_name="maximumRows",
        offset_name="startRowIndex",
    )
    normalize_dates(elements, ["birthdate", "dateModified", "dateOfDeath"])
    members = {int(element["memberDUID"]): element for element in elements}
    for member in members.values():
        normalize_member_email(member)
    LOGGER.info("Loaded %s ParishSoft members", len(members))
    return members


def load_family_workgroups(client: ParishSoftClient) -> dict[int, dict[str, Any]]:
    """Load ParishSoft family workgroups keyed by DUID."""
    LOGGER.info("Loading ParishSoft family workgroups")
    elements = client.get_paginated(
        "families/workgroup/list",
        offset_name="PageNumber",
    )
    family_workgroups = {
        int(element["workgroupDUID"]): {
            "name": element["workgroupName"],
            "duid": element["workgroupDUID"],
            "id": element["workgroupID"],
        }
        for element in elements
    }
    LOGGER.info("Loaded %s ParishSoft family workgroups", len(family_workgroups))
    return family_workgroups


def load_family_groups(client: ParishSoftClient) -> dict[int, str]:
    """Load ParishSoft family group names keyed by ID."""
    LOGGER.info("Loading ParishSoft family groups")
    elements = client.get("families/group/lookup/list")
    family_groups = {
        int(element["famGroupID"]): element["famGroup"] for element in elements
    }
    LOGGER.info("Loaded %s ParishSoft family groups", len(family_groups))
    return family_groups


def load_family_workgroup_memberships(
    client: ParishSoftClient,
    family_workgroups: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Load each family workgroup's membership rows, keyed by workgroup DUID.

    Iterates the known family workgroups and fetches the member list for each.
    Per row it lowercases the email, adds a derived ``"py emails"`` list, and
    copies the family DUID into a normalized ``"py family duid"`` field. Each
    result entry bundles the workgroup id/name with its membership rows.
    """
    LOGGER.info("Loading ParishSoft family workgroup memberships")
    results: dict[int, dict[str, Any]] = {}
    for duid, workgroup in family_workgroups.items():
        elements = client.get_paginated(
            f"families/workgroup/{duid}/list",
            offset_name="PageNumber",
        )
        for element in elements:
            if element.get("email"):
                element["email"] = element["email"].lower()
                element["py emails"] = split_email_addresses(element["email"])
            _copy_first_duid(element, ("familyDUID", "familyId"), "py family duid")
        results[duid] = {
            "duid": duid,
            "id": workgroup["id"],
            "name": workgroup["name"],
            "membership": elements,
        }
        LOGGER.debug(
            "Loaded %s family memberships for workgroup %s",
            len(elements),
            workgroup["name"],
        )
    LOGGER.info(
        "Loaded ParishSoft family workgroup memberships for %s workgroups",
        len(results),
    )
    return results


def load_member_contactinfos(
    client: ParishSoftClient, org_id: int
) -> dict[int, dict[str, Any]]:
    """Load member contact records keyed by contact DUID."""
    LOGGER.info("Loading ParishSoft member contact info")
    elements = client.post_paginated(
        "members/contact/list",
        {"organizationIDs": [org_id]},
    )
    normalize_dates(elements, ["dateOfBirth", "dateOfDeath"])
    contactinfos = {int(element["memberDUID"]): element for element in elements}
    LOGGER.info("Loaded %s ParishSoft member contact records", len(contactinfos))
    return contactinfos


def load_member_workgroups(client: ParishSoftClient) -> dict[int, dict[str, Any]]:
    """Load ParishSoft member workgroups keyed by DUID."""
    LOGGER.info("Loading ParishSoft member workgroups")
    elements = client.get_paginated(
        "members/workgroup/lookup/list",
        offset_name="PageNumber",
    )
    member_workgroups = {
        int(element["id"]): {
            "name": element["name"],
            "duid": int(element["id"]),
            "id": int(element["id"]),
        }
        for element in elements
    }
    LOGGER.info("Loaded %s ParishSoft member workgroups", len(member_workgroups))
    return member_workgroups


def load_member_workgroup_memberships(
    client: ParishSoftClient,
    member_workgroups: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Load each member workgroup's membership rows, keyed by workgroup DUID.

    For every known member workgroup, fetches its membership list and
    normalizes each row: copies the member and family DUIDs into ``"py member
    duid"``/``"py family duid"``, lowercases the email, and adds a derived
    ``"py emailAddresses"`` list. Each result entry bundles the workgroup
    id/name with its membership rows.
    """
    LOGGER.info("Loading ParishSoft member workgroup memberships")
    results: dict[int, dict[str, Any]] = {}
    for duid, workgroup in member_workgroups.items():
        elements = client.get_paginated(
            f"members/workgroup/{duid}/list",
            offset_name="PageNumber",
        )
        for element in elements:
            _copy_first_duid(element, ("memberDUID", "memberId"), "py member duid")
            _copy_first_duid(element, ("familyDUID", "familyId"), "py family duid")
            if element.get("emailAddress"):
                element["emailAddress"] = element["emailAddress"].lower()
                element["py emailAddresses"] = split_email_addresses(
                    element["emailAddress"]
                )
        results[duid] = {
            "duid": duid,
            "id": workgroup["id"],
            "name": workgroup["name"],
            "membership": elements,
        }
        LOGGER.debug(
            "Loaded %s member memberships for workgroup %s",
            len(elements),
            workgroup["name"],
        )
    LOGGER.info(
        "Loaded ParishSoft member workgroup memberships for %s workgroups",
        len(results),
    )
    return results


def load_ministry_types(client: ParishSoftClient) -> dict[int, dict[str, Any]]:
    """Load ParishSoft ministry type records keyed by DUID."""
    LOGGER.info("Loading ParishSoft ministry types")
    elements = client.get_paginated(
        "ministry/type/list",
        offset_name="PageNumber",
    )
    ministry_types = {}
    for element in elements:
        name = element["name"]
        ministry_id = int(element["id"])
        ministry_types[ministry_id] = {"id": ministry_id, "name": name}
    LOGGER.info("Loaded %s ParishSoft ministry types", len(ministry_types))
    return ministry_types


def load_ministry_type_memberships(
    client: ParishSoftClient,
    ministry_types: dict[int, dict[str, Any]],
    progress: ProgressCallback | None = None,
) -> dict[int, dict[str, Any]]:
    """Load each ministry's roster of ministers, keyed by ministry id.

    For every ministry type, fetches the minister list and normalizes each
    row: copies member/family DUIDs into ``"py member duid"``/``"py family
    duid"`` and parses the start/end dates. Each result entry bundles the
    ministry id/name (tolerating either ``name`` or ``ministryTypeName``) with
    its membership rows. One request per ministry makes this the slowest
    collection, so an optional ``progress`` callback hears about each roster
    as ``("ministry_roster", row count)``.
    """
    LOGGER.info("Loading ParishSoft ministry memberships")
    results: dict[int, dict[str, Any]] = {}
    for ministry_id, ministry_type in ministry_types.items():
        elements = client.get_paginated(
            f"ministry/{ministry_id}/minister/list",
            offset_name="PageNumber",
        )
        for element in elements:
            _copy_first_duid(element, ("memberDUID", "memberId"), "py member duid")
            _copy_first_duid(element, ("familyDUID", "familyId"), "py family duid")
        normalize_dates(elements, ["startDate", "endDate"])
        results[ministry_id] = {
            "id": ministry_id,
            "name": ministry_type.get("name") or ministry_type.get("ministryTypeName"),
            "membership": elements,
        }
        _report(progress, "ministry_roster", len(elements))
        LOGGER.debug(
            "Loaded %s ministry memberships for %s",
            len(elements),
            ministry_type.get("name") or ministry_type.get("ministryTypeName"),
        )
    LOGGER.info(
        "Loaded ParishSoft ministry memberships for %s ministries",
        len(results),
    )
    return results


def load_funds(client: ParishSoftClient, org_id: int) -> dict[int, dict[str, Any]]:
    """Load ParishSoft fund names keyed by fund ID."""
    LOGGER.info("Loading ParishSoft funds")
    elements = client.get(f"offering/{org_id}/funds")
    funds = {int(element["fundId"]): element for element in elements}
    LOGGER.info("Loaded %s ParishSoft funds", len(funds))
    return funds


def load_pledges(
    client: ParishSoftClient,
    funds: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Load pledge records keyed by pledge ID, linked to their funds.

    Pledge and start dates are parsed, and each pledge gets a derived ``"py
    fund"`` reference resolved from ``funds`` (None when no fund id is present).
    The fund id key is matched case-insensitively because ParishSoft is
    inconsistent about ``fundID`` vs ``fundId``.
    """
    LOGGER.info("Loading ParishSoft pledges")
    elements = client.get_paginated(
        "offering/pledge/list",
        limit_name="PageSize",
        limit=500,
        offset_name="PageNumber",
    )
    normalize_dates(elements, ["pledgeDate", "pledgeStartDate"])
    for element in elements:
        fund_id = element.get("fundID") or element.get("fundId")
        element["py fund"] = funds.get(int(fund_id)) if fund_id is not None else None
    pledges = {int(element["pledgeID"]): element for element in elements}
    LOGGER.info("Loaded %s ParishSoft pledges", len(pledges))
    return pledges


def load_contribution_details(
    client: ParishSoftClient,
    funds: dict[int, dict[str, Any]],
    pledges: dict[int, dict[str, Any]],
    *,
    start_date: str | None = None,
    family_id: int | None = None,
    member_id: int | None = None,
) -> dict[int, dict[str, Any]]:
    """Load contribution detail records keyed by contribution ID.

    Optional ``start_date``, ``family_id``, and ``member_id`` filters are sent
    only when provided. Contribution dates are parsed, and each record is
    linked to its fund and pledge via derived ``"py fund"``/``"py pledge"``
    fields (None when the referenced id is missing). Field names are matched
    case-insensitively because ParishSoft is inconsistent about ``Id`` vs
    ``ID``. The steps are kept explicit so operational behavior remains easy
    to audit and test.
    """
    LOGGER.info("Loading ParishSoft contribution details")
    params = {}
    if start_date:
        params["startDate"] = start_date
    if family_id is not None:
        params["FamilyId"] = family_id
    if member_id is not None:
        params["MemberId"] = member_id
    elements = client.get_paginated(
        "offering/contributiondetail/list",
        params or None,
        limit_name="PageSize",
        limit=500,
        offset_name="PageNumber",
    )
    normalize_dates(elements, ["contributionDate"])
    for element in elements:
        fund_id = element.get("fundId") or element.get("fundID")
        pledge_id = element.get("pledgeId") or element.get("pledgeID")
        element["py fund"] = funds.get(int(fund_id)) if fund_id is not None else None
        element["py pledge"] = (
            pledges.get(int(pledge_id)) if pledge_id is not None else None
        )
    contributions = {int(element["contributionID"]): element for element in elements}
    LOGGER.info("Loaded %s ParishSoft contribution details", len(contributions))
    return contributions


def _report(progress: ProgressCallback | None, collection: str, count: int) -> None:
    """Tell an optional progress observer that one collection has finished."""
    if progress is not None:
        progress(collection, count)


def _copy_duid(element: dict[str, Any], source: str, target: str) -> None:
    """Copy ``source`` into ``target`` as an int, only if ``source`` exists."""
    if source in element:
        element[target] = int(element[source])


def _copy_first_duid(
    element: dict[str, Any],
    sources: tuple[str, ...],
    target: str,
) -> None:
    """Copy the first present DUID from ``sources`` into ``target`` as an int.

    ParishSoft labels the same identifier differently across endpoints (for
    example ``familyDUID`` vs ``familyId``), so the candidate keys are tried in
    order and the first match wins. If none are present, ``target`` is left
    unset.
    """
    for source in sources:
        if source in element:
            element[target] = int(element[source])
            return


@dataclass(frozen=True, kw_only=True)
class RosterChoice:
    """Which rosters a load asks ParishSoft for, by ID, of each kind (#2729).

    Each roster is at least one request, so a caller that uses a few of them
    saves the rest. Of a kind without an ID, neither the list of names nor a
    roster is read.
    """

    family_workgroups: frozenset[int] = frozenset()
    member_workgroups: frozenset[int] = frozenset()
    ministries: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        """Take any collection of whole numbers, and nothing else: a name or a
        number as text would match no roster, and so look like a missing one."""
        for field in fields(self):
            given = getattr(self, field.name)
            if isinstance(given, str | bytes) or not isinstance(given, Collection):
                raise ConfigError(f"ParishSoft {field.name} must be a set of IDs")
            if any(type(each) is not int for each in given):
                raise ConfigError(f"ParishSoft {field.name} must be whole numbers")
            object.__setattr__(self, field.name, frozenset(given))


@dataclass(frozen=True)
class ParishSoftData:
    """A fully loaded, cross-linked snapshot of one organization's ParishSoft data.

    Aggregates families, members, their workgroups, ministries, contact info,
    and (optionally) giving records (funds, pledges, contributions). The
    records carry the derived ``"py ..."`` link fields populated during
    loading, so callers can traverse relationships without re-querying.

    ``rosters`` is the choice that the load was given, or None for a load
    without one: a full load, but also one with ``load_workgroups=False``, whose
    WorkGroup collections are all empty. With a choice, a roster that wasn't
    asked for has no entry in its ``*_memberships`` collection, while an empty
    one has an entry without rows. The links on the records
    (``"py ministries"`` and the workgroups') come from the loaded rosters
    alone: that one is missing there doesn't mean that the membership has
    ended. So code that takes each missing membership for one that has ended
    must be given a full load.
    """

    organization_id: int
    families: dict[int, dict[str, Any]]
    members: dict[int, dict[str, Any]]
    family_groups: dict[int, str]
    family_workgroups: dict[int, dict[str, Any]]
    family_workgroup_memberships: dict[int, dict[str, Any]]
    member_contactinfos: dict[int, dict[str, Any]]
    member_workgroups: dict[int, dict[str, Any]]
    member_workgroup_memberships: dict[int, dict[str, Any]]
    ministry_types: dict[int, dict[str, Any]]
    ministry_type_memberships: dict[int, dict[str, Any]]
    funds: dict[int, dict[str, Any]]
    pledges: dict[int, dict[str, Any]]
    contributions: dict[int, dict[str, Any]]
    rosters: RosterChoice | None = None


def load_families_and_members(
    client: ParishSoftClient,
    *,
    active_only: bool = True,
    parishioners_only: bool = True,
    include_deceased: bool = False,
    load_contributions: bool | str = False,
    retain_empty_families: bool = False,
    load_workgroups: bool = True,
    progress: ProgressCallback | None = None,
    rosters: RosterChoice | None = None,
    today: dt.date | None = None,
    rows_follow_member: bool = False,
) -> ParishSoftData:
    """Load, cross-link, and filter a full ParishSoft dataset for one org.

    Validates the organization, loads each entity type, links them together
    (members to families, workgroups, ministries, giving records, etc.),
    builds friendly display names, then prunes records per the flags before
    returning a ParishSoftData snapshot.

    Flags:
      - ``active_only``: drop inactive families and members.
      - ``parishioners_only``: keep only families registered at this org.
      - ``include_deceased``: retain deceased members when True.
      - ``retain_empty_families``: retain Families without remaining Members;
        source reconciliation needs these inactive identities, while ordinary
        recipient-oriented tools keep the historical default of dropping them.
      - ``load_contributions``: when truthy, also load funds, pledges, and
        contributions; a string value is used as the contribution start date,
        otherwise giving from one year ago is loaded.
      - ``load_workgroups``: when False, skip family and member workgroups and
        their memberships (one request per workgroup, minutes for a large
        parish) and return them empty, for callers that never use them.
      - ``progress``: optional ``progress(collection, count)`` callback, told
        after each collection finishes (and after each ministry roster), so a
        long-running caller can show which part of the load is under way.
        The collection names are ``funds``, ``pledges``, ``contributions``,
        ``families``, ``family_groups``, ``members``, ``family_workgroups``,
        ``family_workgroup_memberships``, ``member_contactinfos``,
        ``member_workgroups``, ``member_workgroup_memberships``,
        ``ministry_types`` and ``ministry_roster``, reported in load order.
      - ``rosters``: which WorkGroup and Ministry rosters to load; None loads
        every one. Families, members and contacts are always loaded whole. An
        ID that isn't on ParishSoft's list is not asked for, and is then on no
        list of names here either. See ``ParishSoftData`` for how a roster that
        wasn't loaded differs from an empty one.
      - ``today``: the day that decides which Ministry memberships are current,
        and from which a year of giving counts. None reads the computer's own
        date as each membership is linked. A container's clock is UTC, so a
        caller there gives the parish's day.
      - ``rows_follow_member``: which rows of member WorkGroups and Ministries go
        when a family is dropped. By default every row that names the family,
        so that an active member whose row still names a former, dropped family
        loses it, without a word. When True, a row goes only with the member it
        names, whatever family it names. Either way a row that names no member
        goes with the family it names, and one that names neither stays, and a
        family WorkGroup's rows go with their family.

    This is the central ParishSoft aggregation path, so it keeps the
    individual load and link steps explicit for easier operational
    troubleshooting.
    """
    if type(retain_empty_families) is not bool:
        raise ConfigError("ParishSoft retain_empty_families must be boolean")
    if type(load_workgroups) is not bool:
        raise ConfigError("ParishSoft load_workgroups must be boolean")
    if progress is not None and not callable(progress):
        raise ConfigError("ParishSoft progress must be callable")
    if type(rows_follow_member) is not bool:
        raise ConfigError("ParishSoft rows_follow_member must be boolean")
    if rosters is not None and not isinstance(rosters, RosterChoice):
        raise ConfigError("ParishSoft rosters must be a RosterChoice")
    if today is not None and type(today) is not dt.date:
        raise ConfigError("ParishSoft today must be a date")
    with_family_workgroups = with_member_workgroups = load_workgroups
    with_ministries = True
    if rosters is not None:
        with_family_workgroups = bool(rosters.family_workgroups)
        with_member_workgroups = bool(rosters.member_workgroups)
        with_ministries = bool(rosters.ministries)
        if not load_workgroups and (with_family_workgroups or with_member_workgroups):
            raise ConfigError("ParishSoft rosters name workgroups that are not loaded")
    LOGGER.info("Loading full ParishSoft family/member dataset")
    org_id = client.validate_organization()
    funds: dict[int, dict[str, Any]] = {}
    pledges: dict[int, dict[str, Any]] = {}
    contributions: dict[int, dict[str, Any]] = {}
    if load_contributions:
        start_date = (
            load_contributions
            if isinstance(load_contributions, str)
            else one_year_ago(today).isoformat()
        )
        funds = load_funds(client, org_id)
        _report(progress, "funds", len(funds))
        pledges = load_pledges(client, funds)
        _report(progress, "pledges", len(pledges))
        contributions = load_contribution_details(
            client,
            funds,
            pledges,
            start_date=start_date,
        )
        _report(progress, "contributions", len(contributions))
    families = load_families(client, org_id)
    _report(progress, "families", len(families))
    family_groups = load_family_groups(client)
    _report(progress, "family_groups", len(family_groups))
    members = load_members(client, org_id)
    _report(progress, "members", len(members))
    family_workgroups: dict[int, dict[str, Any]] = {}
    family_workgroup_memberships: dict[int, dict[str, Any]] = {}
    if with_family_workgroups:
        family_workgroups = load_family_workgroups(client)
        _report(progress, "family_workgroups", len(family_workgroups))
        family_workgroup_memberships = load_family_workgroup_memberships(
            client, _chosen(family_workgroups, rosters and rosters.family_workgroups)
        )
        _report(
            progress,
            "family_workgroup_memberships",
            len(family_workgroup_memberships),
        )
    member_contactinfos = load_member_contactinfos(client, org_id)
    _report(progress, "member_contactinfos", len(member_contactinfos))
    member_workgroups: dict[int, dict[str, Any]] = {}
    member_workgroup_memberships: dict[int, dict[str, Any]] = {}
    if with_member_workgroups:
        member_workgroups = load_member_workgroups(client)
        _report(progress, "member_workgroups", len(member_workgroups))
        member_workgroup_memberships = load_member_workgroup_memberships(
            client, _chosen(member_workgroups, rosters and rosters.member_workgroups)
        )
        _report(
            progress,
            "member_workgroup_memberships",
            len(member_workgroup_memberships),
        )
    ministry_types: dict[int, dict[str, Any]] = {}
    ministry_type_memberships: dict[int, dict[str, Any]] = {}
    if with_ministries:
        ministry_types = load_ministry_types(client)
        _report(progress, "ministry_types", len(ministry_types))
        ministry_type_memberships = load_ministry_type_memberships(
            client, _chosen(ministry_types, rosters and rosters.ministries), progress
        )
    LOGGER.info("Cross-linking ParishSoft family/member dataset")
    link_families_and_members(families, members)
    link_family_groups(families, family_groups)
    link_family_workgroups(families, family_workgroup_memberships)
    link_family_pledges(families, pledges)
    link_family_contributions(families, contributions)
    link_member_contactinfos(members, member_contactinfos)
    link_member_workgroups(members, member_workgroup_memberships)
    link_member_ministries(members, ministry_type_memberships, today=today)
    make_member_friendly_names(members)
    _filter_families_and_members(
        families,
        members,
        family_workgroup_memberships=family_workgroup_memberships,
        member_workgroup_memberships=member_workgroup_memberships,
        ministry_type_memberships=ministry_type_memberships,
        org_id=org_id,
        active_only=active_only,
        parishioners_only=parishioners_only,
        include_deceased=include_deceased,
        retain_empty_families=retain_empty_families,
        rows_follow_member=rows_follow_member,
    )
    LOGGER.info(
        "Loaded full ParishSoft dataset: %s families, %s members",
        len(families),
        len(members),
    )
    return ParishSoftData(
        organization_id=org_id,
        families=families,
        members=members,
        family_groups=family_groups,
        family_workgroups=family_workgroups,
        family_workgroup_memberships=family_workgroup_memberships,
        member_contactinfos=member_contactinfos,
        member_workgroups=member_workgroups,
        member_workgroup_memberships=member_workgroup_memberships,
        ministry_types=ministry_types,
        ministry_type_memberships=ministry_type_memberships,
        funds=funds,
        pledges=pledges,
        contributions=contributions,
        rosters=rosters,
    )


def _chosen(
    names: dict[int, dict[str, Any]], wanted: frozenset[int] | None
) -> dict[int, dict[str, Any]]:
    """The entries whose rosters are ``wanted``, in ParishSoft's order; all of
    them without a choice."""
    if wanted is None:
        return names
    return {duid: entry for duid, entry in names.items() if duid in wanted}


def link_family_groups(
    families: dict[int, dict[str, Any]],
    family_groups: dict[int, str],
) -> None:
    """Attach family group names to family records."""
    for family in families.values():
        group_id = family.get("famGroupID") or family.get("familyGroupID")
        if group_id is not None:
            family["py family group"] = family_groups.get(int(group_id))


def link_family_workgroups(
    families: dict[int, dict[str, Any]],
    memberships: dict[int, dict[str, Any]],
) -> None:
    """Attach each family's workgroups via its membership rows, in place.

    Resets and populates two derived fields per family: ``"py family
    workgroups"`` (a list) and ``"py workgroups"`` (keyed by workgroup name).
    A row's family is resolved from whichever DUID field is present, since
    endpoints label it inconsistently.
    """
    for family in families.values():
        family["py family workgroups"] = []
        family["py workgroups"] = {}
    for workgroup in memberships.values():
        for element in workgroup["membership"]:
            family_duid = (
                element.get("py family duid")
                or element.get("familyDUID")
                or element.get("familyId")
            )
            if family_duid is not None and int(family_duid) in families:
                family = families[int(family_duid)]
                family["py family workgroups"].append(workgroup)
                family["py workgroups"][workgroup["name"]] = workgroup


def link_family_pledges(
    families: dict[int, dict[str, Any]],
    pledges: dict[int, dict[str, Any]],
) -> None:
    """Attach pledge records to family records."""
    for family in families.values():
        family["py pledges"] = []
    for pledge in pledges.values():
        family_duid = pledge.get("familyID") or pledge.get("familyId")
        if family_duid is not None and int(family_duid) in families:
            families[int(family_duid)]["py pledges"].append(pledge)


def link_family_contributions(
    families: dict[int, dict[str, Any]],
    contributions: dict[int, dict[str, Any]],
) -> None:
    """Attach contribution records to family records."""
    for family in families.values():
        family["py contributions"] = []
    for contribution in contributions.values():
        family_duid = contribution.get("familyId") or contribution.get("familyID")
        if family_duid is not None and int(family_duid) in families:
            families[int(family_duid)]["py contributions"].append(contribution)


def link_member_contactinfos(
    members: dict[int, dict[str, Any]],
    contactinfos: dict[int, dict[str, Any]],
) -> None:
    """Attach contact records to member records."""
    for member_id, member in members.items():
        contactinfo = contactinfos.get(member_id)
        if contactinfo:
            member["py contactInfo"] = contactinfo


def link_member_workgroups(
    members: dict[int, dict[str, Any]],
    memberships: dict[int, dict[str, Any]],
) -> None:
    """Attach each member's workgroups via its membership rows, in place.

    Resets and populates two derived fields per member: ``"py member
    workgroups"`` (a list) and ``"py workgroups"`` (keyed by workgroup name),
    matching rows on the normalized ``"py member duid"``.
    """
    for member in members.values():
        member["py member workgroups"] = []
        member["py workgroups"] = {}
    for workgroup in memberships.values():
        for element in workgroup["membership"]:
            member_duid = element.get("py member duid")
            if member_duid in members:
                member = members[member_duid]
                member["py member workgroups"].append(workgroup)
                member["py workgroups"][workgroup["name"]] = workgroup


def link_member_ministries(
    members: dict[int, dict[str, Any]],
    memberships: dict[int, dict[str, Any]],
    *,
    today: dt.date | None = None,
) -> None:
    """Attach each member's current ministry roles under ``"py ministries"``.

    Resets every member's ministry map first, then adds an entry per ministry
    that the member currently belongs to (per ``ministry_membership_is_current``
    as of ``today``; expired or future memberships are skipped). Each entry records
    the role, start/end dates, member/family DUIDs, and the raw source row.
    Keyed by ministry name, so a member can hold at most one entry per ministry.
    """
    for member in members.values():
        member["py ministries"] = {}
    for ministry in memberships.values():
        for element in ministry["membership"]:
            member_duid = element.get("py member duid")
            if member_duid in members and ministry_membership_is_current(
                element, today=today
            ):
                member = members[member_duid]
                family = member.get("py family") or {}
                member["py ministries"][ministry["name"]] = {
                    "id": ministry["id"],
                    "name": ministry["name"],
                    "role": element.get("ministryRoleName"),
                    "start date": element.get("startDate"),
                    "end date": element.get("endDate"),
                    "member duid": member_duid,
                    "family duid": element.get("py family duid")
                    or family.get("familyDUID"),
                    "record": element,
                }


def make_member_friendly_names(members: dict[int, dict[str, Any]]) -> None:
    """Populate first-last and last-first display names on each member.

    Uses the member's preferred first name (nickname when available). Adds
    ``"py friendly name FL"`` ("First Last") and ``"py friendly name LF"``
    ("Last, First"), trimming stray separators so a missing first or last name
    does not leave a dangling space or comma.
    """
    for member in members.values():
        first = get_member_preferred_first(member)
        last = member.get("lastName", "")
        member["py friendly name FL"] = f"{first} {last}".strip()
        member["py friendly name LF"] = f"{last}, {first}".strip(", ")


def _filter_families_and_members(
    families: dict[int, dict[str, Any]],
    members: dict[int, dict[str, Any]],
    *,
    family_workgroup_memberships: dict[int, dict[str, Any]],
    member_workgroup_memberships: dict[int, dict[str, Any]],
    ministry_type_memberships: dict[int, dict[str, Any]],
    org_id: int,
    active_only: bool,
    parishioners_only: bool,
    include_deceased: bool,
    retain_empty_families: bool,
    rows_follow_member: bool = False,
) -> None:
    """Prune out-of-scope members and families and their dangling memberships.

    Runs in two passes. First, members that are deceased (unless
    ``include_deceased``) or inactive (when ``active_only``) are flagged
    inactive, detached from their family, removed from workgroup/ministry
    rosters, and deleted. Second, families are dropped when they have no
    retained members, or (per the flags) when the family itself is inactive or
    is not a registered parishioner of ``org_id``; their remaining members and
    membership rows are cleaned up too: every row that names the family or,
    with ``rows_follow_member``, every row that names one of its members.
    Mutates all passed collections in place.

    The steps are kept explicit so operational behavior remains easy to audit
    and test.
    """
    for member in members.values():
        member["py active"] = True
    for member_id, member in list(members.items()):
        if (not include_deceased and member_is_deceased(member)) or (
            active_only and not member_is_active(member)
        ):
            member["py active"] = False
            family = member.get("py family")
            if family is not None:
                family["py members"] = [
                    item
                    for item in family.get("py members", [])
                    if int(item["memberDUID"]) != member_id
                ]
            _remove_memberships_for_member(
                member_id,
                member_workgroup_memberships,
                ministry_type_memberships,
            )
            del members[member_id]
    for family_id, family in list(families.items()):
        retained_members = any(
            member.get("py active") for member in family.get("py members", [])
        )
        remove_family = (
            (not retained_members and not retain_empty_families)
            or (active_only and not family_is_active(family))
            or (parishioners_only and not family_is_parishioner(family, org_id))
        )
        if remove_family:
            for member in family.get("py members", []):
                members.pop(int(member["memberDUID"]), None)
                if rows_follow_member:
                    _remove_memberships_for_member(
                        int(member["memberDUID"]),
                        member_workgroup_memberships,
                        ministry_type_memberships,
                    )
            _remove_memberships_for_family(
                family_id,
                family_workgroup_memberships,
                member_workgroup_memberships,
                ministry_type_memberships,
                rows_follow_member=rows_follow_member,
            )
            del families[family_id]


def _remove_memberships_for_family(
    family_id: int,
    family_workgroup_memberships: dict[int, dict[str, Any]],
    member_workgroup_memberships: dict[int, dict[str, Any]],
    ministry_type_memberships: dict[int, dict[str, Any]],
    *,
    rows_follow_member: bool = False,
) -> None:
    """Drop membership rows in every collection that reference the given family.

    Filters each group's membership list across the three workgroup/ministry
    collections, removing rows tied to ``family_id`` so excluded families leave
    no orphaned references behind. With ``rows_follow_member``, a row that
    names a member stays: it goes only with that member.
    """
    for collection in (
        family_workgroup_memberships,
        member_workgroup_memberships,
        ministry_type_memberships,
    ):
        for group in collection.values():
            group["membership"] = [
                item
                for item in group["membership"]
                # -1 is a sentinel for "no family id on this row"; it can never
                # equal a real family_id, so such rows are always retained.
                if (rows_follow_member and item.get("py member duid"))
                or int(
                    item.get("py family duid")
                    or item.get("familyDUID")
                    or item.get("familyId")
                    or -1
                )
                != family_id
            ]


def _remove_memberships_for_member(
    member_id: int,
    member_workgroup_memberships: dict[int, dict[str, Any]],
    ministry_type_memberships: dict[int, dict[str, Any]],
) -> None:
    """Drop membership rows in member-scoped collections for the given member.

    Filters the workgroup and ministry membership lists so an excluded member
    leaves no orphaned references behind.
    """
    for collection in (member_workgroup_memberships, ministry_type_memberships):
        for group in collection.values():
            group["membership"] = [
                item
                for item in group["membership"]
                # -1 is a sentinel for "no member id"; it never matches a real
                # member_id, so rows lacking an id are always kept.
                if int(item.get("py member duid") or item.get("memberDUID") or -1)
                != member_id
            ]


def family_is_active(family: dict[str, Any]) -> bool:
    """Return True if the family is active in ParishSoft.

    A family in the "Inactive" family group is always inactive; otherwise it
    is considered active when at least one of its members is active.
    """
    if family.get("py family group") == "Inactive":
        return False
    return any(member_is_active(member) for member in family.get("py members", []))


BUSINESS_LOGISTICS_WORKGROUP_NAME = "Business Logistics Email"


def family_business_logistics_emails(
    family: dict[str, Any],
    member_workgroups: dict[int, dict[str, Any]],
    log: Any | None = None,
) -> list[str]:
    """Return the family's best business-logistics contact email addresses.

    Convenience wrapper over family_workgroup_emails for the
    "Business Logistics Email" workgroup, returning only the address list.
    """
    _members, emails = family_workgroup_emails(
        family,
        member_workgroups,
        BUSINESS_LOGISTICS_WORKGROUP_NAME,
        log=log,
    )
    return emails


def family_business_logistics_emails_members(
    family: dict[str, Any],
    member_workgroups: dict[int, dict[str, Any]],
    log: Any | None = None,
) -> list[dict[str, Any]]:
    """Return the member records behind a family's business-logistics emails.

    Convenience wrapper over family_workgroup_emails for the
    "Business Logistics Email" workgroup, returning only the member list.
    """
    members, _emails = family_workgroup_emails(
        family,
        member_workgroups,
        BUSINESS_LOGISTICS_WORKGROUP_NAME,
        log=log,
    )
    return members


def family_workgroup_emails(
    family: dict[str, Any],
    member_workgroups: dict[int, dict[str, Any]],
    workgroup_name: str,
    *,
    log: Any | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (members, emails) for a family using a layered precedence search.

    Resolves the named workgroup, then tries successive sources and returns at
    the first that yields any address: (1) family members who belong to that
    workgroup, (2) the family heads, (3) any family member, and finally (4) the
    family-level email field. Emails are de-duplicated while preserving order
    (a dict is used as an ordered set). If the workgroup is not found, logs an
    error when ``log`` is provided and returns empty lists. This preserves the
    legacy precedence order.
    """
    target = next(
        (
            workgroup
            for workgroup in member_workgroups.values()
            if workgroup["name"] == workgroup_name
        ),
        None,
    )
    if target is None:
        if log is not None:
            log.error("DID NOT FIND %s MEMBER WORKGROUP!", workgroup_name)
        return [], []
    selected_members: list[dict[str, Any]] = []
    emails: dict[str, bool] = {}
    family_members = {
        int(member["memberDUID"]): member for member in family.get("py members", [])
    }
    for row in target.get("membership", []):
        member_duid = (
            row.get("py member duid") or row.get("memberDUID") or row.get("memberId")
        )
        if member_duid is None or int(member_duid) not in family_members:
            continue
        member = family_members[int(member_duid)]
        member_emails = member_email_addresses(member)
        if member_emails:
            selected_members.append(member)
            for email in member_emails:
                emails[email] = True
    if emails:
        return selected_members, list(emails)

    for member in get_family_heads(family).values():
        member_emails = member_email_addresses(member)
        if member_emails:
            selected_members.append(member)
            for email in member_emails:
                emails[email] = True
    if emails:
        return selected_members, list(emails)

    for member in family.get("py members", []):
        member_emails = member_email_addresses(member)
        if member_emails:
            selected_members.append(member)
            for email in member_emails:
                emails[email] = True
    if emails:
        return selected_members, list(emails)

    for email in family.get("py eMailAddresses", []):
        emails[email.lower()] = True
    return selected_members, list(emails)


def ministry_membership_is_current(
    membership: dict[str, Any],
    *,
    today: dt.date | None = None,
) -> bool:
    """Return True if a ministry membership is active as of ``today``.

    ``today`` defaults to the current date (injectable for testing). A
    membership with neither a start nor an end date is treated as not current.
    Otherwise it is current when its start date is not in the future and its
    end date (if any) has not yet passed; the end date is treated as
    exclusive, so a membership ending today is no longer current.
    """
    current = today or dt.date.today()
    start_date = _parse_optional_date(membership.get("startDate"))
    end_date = _parse_optional_date(membership.get("endDate"))
    if start_date is None and end_date is None:
        return False
    if start_date and start_date > current:
        return False
    return not (end_date and end_date <= current)


def one_year_ago(today: dt.date | None = None) -> dt.date:
    """Return the date one year before ``today`` (defaults to the current date).

    Handles the Feb 29 edge case: in a non-leap target year the prior year has
    no Feb 29, so the day is clamped to Feb 28.
    """
    current = today or dt.date.today()
    try:
        return current.replace(year=current.year - 1)
    except ValueError:
        return current.replace(year=current.year - 1, day=28)


def _parse_optional_date(value: Any) -> dt.date | None:
    """Coerce a value into a date, accepting several input forms.

    Returns None for None/empty. Passes through existing date objects (taking
    the date part of a datetime) and parses ISO-format strings. Any other type
    raises ConfigError. Being tolerant of already-parsed values makes
    normalization idempotent.
    """
    if value in (None, ""):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value).date()
        except ValueError as exc:
            raise ConfigError(f"invalid date value: {value!r}") from exc
    raise ConfigError(f"invalid date value: {value!r}")


def family_is_parishioner(family: dict[str, Any], org_id: int | str | None) -> bool:
    """Return True if the family is registered at the given organization.

    Compares the family's registered organization ID against ``org_id``
    (coercing both to int). Returns False if either side is missing, so a
    family with no registration is never treated as a parishioner.
    """
    if org_id is None or family.get("registeredOrganizationID") is None:
        return False
    return int(family["registeredOrganizationID"]) == int(org_id)


# The ``memberType`` values that make a member a head of household, in the
# order heads are listed.
HEAD_MEMBER_TYPE_ORDER = ("Head", "Husband", "Wife")
HEAD_MEMBER_TYPES = frozenset(HEAD_MEMBER_TYPE_ORDER)
# The ``memberType`` values that make a member a child of the household.
CHILD_MEMBER_TYPES = frozenset({"Child", "Son", "Daughter"})


def get_family_heads(family: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Return the family's head members keyed by member DUID.

    Heads are members whose ``memberType`` is in ``HEAD_MEMBER_TYPES``.
    Returns an empty dict when the family has no such members.
    """
    return {
        int(member["memberDUID"]): member
        for member in family.get("py members", [])
        if member.get("memberType") in HEAD_MEMBER_TYPES
    }


def household_order(member: dict[str, Any]) -> tuple[int, int, str, int]:
    """Return the sort key that lists one family's members in household order.

    Heads of household come first (Head, then Husband, then Wife), then the
    other adults, then the children, oldest first; a child without a birth
    date follows the dated ones, and equal members are in member DUID order.
    Types are compared exactly, as ``get_family_heads`` compares them: any
    other, unknown or differently spelled type is another adult's. A type
    that is not text counts as missing, and so does a birth date that is
    neither text nor a date.

    The key is only for showing members. Nothing stored may depend on it: a
    member's type and birth date can change with any refresh.

    Every list of one family's members, and every family name built from its
    heads, is sorted by this function. Its one SQL twin, for what a database
    searches or sorts by, is ``stewardship_household_order_v1`` (frozen
    migration 0246); the database tests require the two to agree, so change
    them together.
    """
    kind, duid = member.get("memberType"), int(member["memberDUID"])
    if not isinstance(kind, str):
        kind = ""
    if kind in HEAD_MEMBER_TYPES:
        return (0, HEAD_MEMBER_TYPE_ORDER.index(kind), "", duid)
    if kind in CHILD_MEMBER_TYPES:
        born = member.get("birthdate")
        born = str(born) if isinstance(born, (str, dt.date)) else ""
        return (2, 0 if born else 1, born, duid)
    return (1, 0, "", duid)


def member_is_deceased(member: dict[str, Any]) -> bool:
    """Return True if the member's status is "Deceased"."""
    return member.get("memberStatus") == "Deceased"


def member_is_active(member: dict[str, Any]) -> bool:
    """Return True if the member is neither inactive nor deceased."""
    return member.get("memberStatus") != "Inactive" and not member_is_deceased(member)


# Families rules: which Families a mailing is sent to (stewardship #1393).
# A rule is a plain mapping. ``None`` is the legacy rule, today's
# family_is_active and family_is_parishioner, which other tools keep using.
# A preset names the Family groups it takes (by exact name: ParishSoft's
# group list is fixed) and always requires registration and an Active
# Member; ``advanced`` lists ``registered``, ``family_groups`` ({id, name},
# id 0 meaning no group) and ``member_statuses``.
FAMILY_RULE_PRESET_GROUPS = {
    "active_parishioners": ("Active",),
    "active_parishioners_and_staff": ("Active", "Staff"),
}
FAMILY_RULE_MEMBER_STATUSES = ("Active", "ActOther", "Unknown")
# ParishSoft's screen label for a Family with no group (``famGroupID`` 0),
# which is not an entry of the group lookup.
NO_FAMILY_GROUP_ID = 0
NO_FAMILY_GROUP_NAME = "No Family Group"


def family_rule_member_statuses(rule: dict[str, Any]) -> tuple[str, ...]:
    """Return the Member statuses a preset or Advanced rule accepts."""
    if rule["rule"] in FAMILY_RULE_PRESET_GROUPS:
        return ("Active",)
    return tuple(rule["member_statuses"])


def member_matches_rule(member: dict[str, Any], rule: dict[str, Any] | None) -> bool:
    """Return True if the member counts for the rule (legacy: not Inactive/Deceased).

    A preset or Advanced rule compares ``memberStatus`` exactly with its
    statuses, none of which is Inactive or Deceased.
    """
    if rule is None:
        return member_is_active(member)
    return member.get("memberStatus") in family_rule_member_statuses(rule)


def _family_in_rule_groups(family: dict[str, Any], rule: dict[str, Any]) -> bool:
    """Return True if the family's group is one the rule chose.

    Presets match the group's exact name. Advanced matches ``famGroupID``;
    its id 0 choice matches a family with no group, and also a group named
    exactly "No Family Group" should the lookup ever hold one.
    """
    name = family.get("py family group")
    if rule["rule"] in FAMILY_RULE_PRESET_GROUPS:
        return name in FAMILY_RULE_PRESET_GROUPS[rule["rule"]]
    chosen = {group["id"] for group in rule["family_groups"]}
    group_id = family.get("famGroupID")
    if not group_id:
        return NO_FAMILY_GROUP_ID in chosen
    return group_id in chosen or (
        NO_FAMILY_GROUP_ID in chosen and name == NO_FAMILY_GROUP_NAME
    )


def family_matches_rule(
    family: dict[str, Any], rule: dict[str, Any] | None, org_id: int | str | None
) -> bool:
    """Return True if the family is one the rule selects.

    Every rule joins three conditions with AND: registration at ``org_id``
    (Advanced may not require it), the Family group, and at least one member
    the rule accepts. The legacy rule (``None``) is exactly today's
    family_is_active and family_is_parishioner.
    """
    if rule is None:
        return family_is_active(family) and family_is_parishioner(family, org_id)
    registered = rule["rule"] in FAMILY_RULE_PRESET_GROUPS or rule["registered"]
    return (
        (not registered or family_is_parishioner(family, org_id))
        and _family_in_rule_groups(family, rule)
        and any(
            member_matches_rule(member, rule) for member in family.get("py members", [])
        )
    )


def get_member_public_phones(member: dict[str, Any]) -> list[dict[str, str]]:
    """Return the member's publishable phone numbers as ``{number, type}`` dicts.

    Honors the family's "publish phone" privacy flag: returns an empty list
    when publishing is disallowed. Includes the mobile ("cell") and home
    numbers when present.
    """
    if not member.get("family_PublishPhone"):
        return []
    phones = []
    for key, phone_type in (("mobilePhone", "cell"), ("homePhone", "home")):
        if member.get(key):
            phones.append({"number": member[key], "type": phone_type})
    return phones


def get_member_public_email(member: dict[str, Any]) -> str | None:
    """Return the member's primary publishable email, or None.

    Honors the family's "publish email" privacy flag, returning None when
    publishing is disallowed or when the member has no email; otherwise returns
    the first normalized address. Rosters use ``get_member_public_emails``.
    """
    if not member.get("family_PublishEMail"):
        return None
    emails = member.get("py emailAddresses") or []
    return emails[0] if emails else None


def get_member_public_emails(member: dict[str, Any]) -> list[str]:
    """Return all of the member's publishable, plausibly valid email addresses.

    Honors the family's "publish email" privacy flag (an empty list when
    publishing is disallowed). Addresses come from ``member_email_addresses``
    (lowercased, de-duplicated, in field order); fragments that are not a
    plain address, such as a comma-joined value, are dropped (#2260).
    """
    if not member.get("family_PublishEMail"):
        return []
    return [a for a in member_email_addresses(member) if is_plain_email_address(a)]


def get_member_preferred_first(member: dict[str, Any]) -> str:
    """Return the member's preferred first name, favoring a nickname.

    Uses the nickname from linked contact info when available, otherwise falls
    back to the member's ``firstName``.
    """
    contact_info = member.get("py contactInfo") or {}
    return contact_info.get("nickName") or member["firstName"]


def salutation_for_members(members: list[dict[str, Any]]) -> tuple[str, str]:
    """Build a (first-name phrase, last-name) salutation for one or more members.

    The two returned parts are typically joined as "<first part> <last part>"
    by the caller. Behavior by case:
      - one member: their preferred first and last name.
      - all members share a last name: their first names joined ("A and B", or
        an Oxford-comma list for three or more) with the shared last name.
      - exactly two members with differing last names: the first member's full
        name plus the second's first name, returning the second's last name.
      - three or more with mixed last names: full "First Last" names for all but
        the last member, then the final member's first and last name.

    Preferred first names (nicknames) are used throughout. Raises ConfigError
    when ``members`` is empty.
    """
    if not members:
        raise ConfigError("salutation requires at least one member")
    if len(members) == 1:
        return get_member_preferred_first(members[0]), members[0]["lastName"]
    first_names = [get_member_preferred_first(member) for member in members]
    all_same_last = all(
        member["lastName"] == members[0]["lastName"] for member in members
    )
    if all_same_last:
        if len(first_names) == 2:
            first = " and ".join(first_names)
        else:
            first = ", ".join(first_names[:-1]) + f", and {first_names[-1]}"
        return first, members[0]["lastName"]
    if len(members) == 2:
        return (
            f"{first_names[0]} {members[0]['lastName']} and {first_names[1]}",
            members[1]["lastName"],
        )
    names = [
        f"{first_names[index]} {member['lastName']}"
        for index, member in enumerate(members[:-1])
    ]
    return ", ".join(names) + f", and {first_names[-1]}", members[-1]["lastName"]
