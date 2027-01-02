"""Reads the names of ministries and workgroups from ParishSoft, for
``lookups``.

It asks which organizations the key opens, and goes on only if the one that
Sync is set up for is among them. Then it reads the one list. Unlike a
calendar's, that list is all there is: an entity that isn't on it is gone.
So nothing may pass for a list that isn't one. One that isn't shown to be whole
by ParishSoft's own count, and a row that can't be read, are failures, each
told in one of the sentences here (``lookups.Failed``), raised without the
error that caused it: ParishSoft's words never reach anyone. And an empty list
makes nothing missing.

Only ``lookups`` and Settings' Check connection import this module, once the
first of them needs it. It uses
the client that the command-line tools share, without its files and its waits
(``Client``), through a connection that is bounded (``bounded``).
"""

from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple

from parishkit.config import ConfigError
from parishkit.parishsoft import (
    DEFAULT_API_BASE_URL,
    MAXIMUM_REREADS,
    ORGANIZATION_FIELDS,
    ROW_TOTAL_FIELDS,
    ParishSoftAPIError,
    ParishSoftClient,
    ParishSoftConfig,
)
from parishkit.retry import RetryPolicy

from . import bounded
from .lookups import Answer, Failed
from .names import Found, plain

API = DEFAULT_API_BASE_URL
ORGANIZATIONS = "organizations/search"
MOST_BYTES = 2 * 1024 * 1024  # of one lookup's answers together
# The largest number of an organization that the shared client takes: it has
# ``1 <= self.organization_id < 2**31`` in ``ParishSoftConfig.__post_init__``.
# One it refuses must never be confirmed, as no lookup could be made with it.
LARGEST = 2**31 - 1

REFUSED = "ParishSoft refused the key. It may have been replaced or withdrawn."
# Not a word about the key itself: a site that is closed for now says the same.
NOT_ALLOWED = (
    "ParishSoft doesn't allow this now. If that stays so, ask ParishSoft what "
    "the key may read."
)
ANOTHER = (
    "The ParishSoft key doesn't open the organization that Sync is set up for. "
    "Nothing was changed."
)
OPENS_NONE = (
    "This key opens no organization. Ask ParishSoft what the key may read, or "
    "choose another key."
)
BUSY = "ParishSoft can't answer now. Try again in a few minutes."
NOT_WHOLE = (
    "ParishSoft's list didn't come whole. It may have changed meanwhile. "
    "Try again in a few minutes."
)
UNCLEAR = bounded.unclear("ParishSoft")


class Kind(NamedTuple):
    """Where a kind's list is, the fields of a row that hold its ID and its
    name, and whether the list is asked for by the organization's number."""

    endpoint: str
    id: str
    name: str
    by_organization: bool


KINDS = {
    "ps_ministry": Kind("ministry/type/list", "id", "name", True),
    "ps_member_workgroup": Kind("members/workgroup/lookup/list", "id", "name", True),
    # ParishSoft has no such parameter for this one.
    "ps_family_workgroup": Kind(
        "families/workgroup/list", "workgroupDUID", "workgroupName", False
    ),
}


class Client(ParishSoftClient):
    """The shared client without its waits: it neither sends a request again
    nor reads a changed list again, for which it sleeps up to 10 seconds. The
    person who waits can try again."""

    _rereads = MAXIMUM_REREADS  # as if it had used them all

    def _own_organization(self, endpoint, rows):
        """Every row: ``every`` leaves out the other organizations' itself,
        once it has seen that the list is whole."""
        return rows


class Session(bounded.Session):
    """The connection to the organizations and the one list. ``read`` is how
    many bytes have come, and ``total`` how many rows the newest answer that
    says so gives the list."""

    def __init__(self, ends: float, endpoint: str):
        super().__init__(
            ends, "ParishSoft", (f"{API}/{ORGANIZATIONS}", f"{API}/{endpoint}")
        )
        self.read = 0
        self.total: int | None = None

    def request(self, method, url, **kwargs) -> bounded.Reply:
        """One request, unless all the answers together are too large."""
        reply = super().request(method, url, **kwargs)
        self.read += len(reply.content)
        if self.read > MOST_BYTES:
            raise Failed(UNCLEAR)
        if (count := total(reply)) is not None:
            self.total = count
        return reply


def total(reply: bounded.Reply) -> int | None:
    """How many rows ParishSoft says that the whole list has: beside the
    rows, or in the first of them."""
    try:
        page = reply.json()
        if isinstance(page, dict):
            count = page["pagingInfo"]["totalRecords"]
        else:
            count = page[0]["recordCount"]
    except (ValueError, LookupError, TypeError):
        return None
    return count if type(count) is int else None


def client_for(session: Session, credential: str, organization: int | None) -> Client:
    """The client that asks through ``session``."""
    return Client(
        ParishSoftConfig(
            api_key=credential,
            cache_dir=Path(),
            cache_enabled=False,
            organization_id=organization,
        ),
        session=session,
        retry_policy=RetryPolicy(attempts=1),
    )


def organizations(credential: str, ends: float) -> dict[int, str]:
    """The organizations that the key opens: their numbers and names, for
    the person who says which one is the parish's (Settings). Raises
    ``Failed``."""
    with Session(ends, ORGANIZATIONS) as session:
        client = client_for(session, credential, None)
        try:
            rows = client.post_uncached(ORGANIZATIONS, {})
        except ParishSoftAPIError:
            raise Failed(why(session.last)) from None
        if not rows:
            opens_none = session.last.content.strip() == b"[]"
            raise Failed(OPENS_NONE if opens_none else UNCLEAR)
    if not isinstance(rows, list):
        raise Failed(UNCLEAR)
    found = {}
    for row in rows:
        try:
            number, name = row["organizationID"], plain(row["organizationReportName"])
        except (LookupError, TypeError):
            raise Failed(UNCLEAR) from None
        if type(number) is not int or not 1 <= number <= LARGEST or not name:
            raise Failed(UNCLEAR)
        if number in found:
            raise Failed(UNCLEAR)
        found[number] = name
    return found


def every(kind: str, credential: str, organization: int, ends: float) -> Answer:
    """All the entities of ``kind`` that ``organization`` (its number) has,
    as the whole truth. Raises ``Failed``.

    A parish may have none, such as no family workgroups. Then ParishSoft
    gives an empty list, which is an answer and no failure. But it never counts
    as the whole truth: nothing is taken for missing because of it."""
    about = KINDS[kind]
    with Session(ends, about.endpoint) as session:
        client = client_for(session, credential, organization)
        try:
            check(client, session)
            session.total = None  # no number in that answer is the list's
            asked = {"organizationId": organization} if about.by_organization else None
            rows = client.get_paginated(about.endpoint, asked)
        except ParishSoftAPIError:
            raise Failed(why(session.last)) from None
        except (ConfigError, ValueError, LookupError, TypeError, AttributeError):
            raise Failed(UNCLEAR) from None
        # The client takes any answer without rows for the end of the list.
        if session.total is None and not rows:
            # A list that counts in its rows has nowhere to say that it has
            # none. No other answer than that list, without any, will do.
            counts_in_rows = about.endpoint in ROW_TOTAL_FIELDS
            if not counts_in_rows or session.last.content.strip() != b"[]":
                raise Failed(UNCLEAR)
        elif session.total != len(rows):
            raise Failed(NOT_WHOLE)
    field, _ = ORGANIZATION_FIELDS[about.endpoint]
    came, found = set(), {}
    for row in rows:
        number, name, owner = (row.get(each) for each in (about.id, about.name, field))
        if type(number) is not int or number < 1 or not isinstance(name, str):
            raise Failed(UNCLEAR)
        # Every row names its organization (docs/parishsoft-api-analysis.md).
        # One that doesn't can't be shown to be the parish's, and leaving it
        # out would make it missing. Only a key that opens several
        # organizations may bring another's.
        if type(owner) is not int or owner < 1:
            raise Failed(UNCLEAR)
        came.add(number)
        if owner == organization:
            found[number] = Found(name)
        elif client.organizations_reached == 1:
            raise Failed(UNCLEAR)
    if len(came) != len(rows):
        # A row that came twice stands in the count for one that didn't come.
        raise Failed(NOT_WHOLE)
    return Answer(found, whole=bool(found))


def read(
    kind: str, credential: str, organization: int, ids: Collection[int], ends: float
) -> Answer:
    """What the entities ``ids`` are called, and which of them ParishSoft
    doesn't have. The rest of the list is dropped. Of an empty list, they are
    what it gave no clear answer about. Raises ``Failed``."""
    found = every(kind, credential, organization, ends).found
    if not found:
        return Answer({}, unsure=ids)
    return Answer(
        {each: found[each] for each in ids if each in found},
        gone={each for each in ids if each not in found},
    )


def check(client: ParishSoftClient, session: Session) -> None:
    """See to it that the key opens the organization that Sync is set up
    for. Another's list has none of this parish's ministries."""
    try:
        client.validate_organization()
    except ConfigError:
        listed = session.last.json() if session.last.content else None
        known = isinstance(listed, list) and all(
            isinstance(each, dict) and "organizationID" in each for each in listed
        )
        raise Failed(ANOTHER if known else UNCLEAR) from None


def why(reply: bounded.Reply) -> str:
    """The words for the newest answer, which the client didn't accept: by
    its code, and by whether it is a page of a list at all."""
    if reply.status_code == 401:
        return REFUSED
    if reply.status_code == 403:
        return NOT_ALLOWED
    if reply.status_code in (408, 429) or reply.status_code >= 500:
        return BUSY
    try:
        page = reply.json()
    except ValueError:
        return UNCLEAR
    rows = page.get("data") if isinstance(page, dict) else page
    return NOT_WHOLE if isinstance(rows, list) else UNCLEAR
