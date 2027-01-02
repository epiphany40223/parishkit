"""What Sync says of an answer from ParishSoft that it can't use, for the lookups
(``modules.parishsoft``) and for the download: in Sync's own words, and never
ParishSoft's, which could name a person."""

from parishkit.sync.modules import bounded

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
BUSY = "ParishSoft can't answer now. Try again in a few minutes."
NOT_WHOLE = (
    "ParishSoft's list didn't come whole. It may have changed meanwhile. "
    "Try again in a few minutes."
)
UNCLEAR = bounded.unclear("ParishSoft")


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


def not_opened(reply: bounded.Reply) -> str:
    """The words for the newest answer, which should list the organizations that
    the key opens and doesn't have the parish's."""
    listed = reply.json() if reply.content else None
    known = isinstance(listed, list) and all(
        isinstance(each, dict) and "organizationID" in each for each in listed
    )
    return ANOTHER if known else UNCLEAR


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
