"""The configuration request status read, moved out of its page's view.

Change status (``ministry_views.configuration_request``) reads a request
through ``change_receipt``: the reader's own, or another Administrator's live
end-date change (#2874). ``receipt``, which the retired ``config request
show`` command shared (#2780), reads only the actor's own request, for the
editors that follow the change they just made; ``pk-admin get
configuration_request`` reads the page itself. Neither takes a request:
``caller`` is the page's request or an ``AdminCaller``.
"""

from dataclasses import replace

from django.db import DatabaseError, transaction
from django.utils.translation import gettext as _

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.live_end_date import (
    end_change_author,
    refusal_text,
)
from parishkit.stewardship.observability import debug_swallowed
from parishkit.stewardship.source.catalog_names import ministry_display_name
from parishkit.stewardship.source.ministry_catalog import (
    configured_organization,
    last_names,
)
from parishkit.stewardship.source.version_models import SnapshotMinistry

from .campaign_preview import ministries_words
from .configuration_requests import request_status
from .content_forms import PLAIN_TEXT_LEFT, plain_text_left
from .policy import Capability, allows
from .request_models import ConfigurationChangeRequest
from .sessions import authenticated_admin


def readable_status(request_id, reader_id):
    """The request Change status may show reader ``reader_id``, and its author.

    Returns ``(status, author_id)``: the reader's own request with
    ``author_id`` None, else another Administrator's live end-date change
    with its author's id, so a stuck change can be cancelled while its
    author is away (#2874). Any other request of another actor, or an
    unknown one, raises ``LookupError``, as before. The caller has already
    admitted the reader with the configuration capability.
    """
    try:
        return request_status(request_id=request_id, actor_id=reader_id), None
    except LookupError:
        author_id = end_change_author(request_id)
        if author_id is None:
            raise
        return request_status(request_id=request_id, actor_id=author_id), author_id


def _checked(caller, service, status):
    """``status`` with its refusal text, after the page's recheck of access.

    A refused live end-date change says why (#944). A revocation committed
    while the status was read raises ``PermissionError``.
    """
    status = replace(status, refusal=refusal_text(status))
    if not allows(
        authenticated_admin(caller, store=service.store, read_only=True),
        Capability.CONFIGURE,
    ):
        raise PermissionError("Configuration access was revoked.")
    return status


def receipt(caller, service, request_id, actor):
    """The actor's own request status, then the page's recheck of access.

    Runs inside the caller's transaction, which the page also renders in.
    Only the admitted ``actor``'s requests are found: another's, or an
    unknown one, raises ``LookupError``. A revocation committed while it
    read raises ``PermissionError``.
    """
    status = request_status(request_id=request_id, actor_id=actor.identity)
    return _checked(caller, service, status)


def change_receipt(caller, service, request_id, actor):
    """Change status's read: ``(status, author_id)`` (``readable_status``).

    Like ``receipt``, but another Administrator's live end-date change is
    found too, with its author's id (None for the reader's own request).
    """
    status, author_id = readable_status(request_id, actor.identity)
    return _checked(caller, service, status), author_id


def _ministry_lists(request_id):
    """An applied request's Ministries before and after, and its base document.

    None unless its patch updates a campaign's Ministries. The patch is read
    first, so no other change loads the version it was made on.
    """
    requests = ConfigurationChangeRequest.objects.filter(pk=request_id)
    patch = requests.values_list("patch", flat=True).first()
    for item in patch if isinstance(patch, list) else ():
        if (
            isinstance(item, dict)
            and item.get("operation") == "update"
            and item.get("section") == "campaigns"
            and "ministry_duids" in (item.get("values") or {})
        ):
            break
    else:
        return None
    document = requests.select_related("base").get().base.canonical_document
    before = next(
        (
            row["values"].get("ministry_duids") or []
            for row in document["sections"].get("campaigns", [])
            if row["id"] == item["id"]
        ),
        [],
    )
    return set(before), set(item["values"]["ministry_duids"] or []), document


def ministries_line(status):
    """The Ministries an applied change removed and added, by name, or None.

    A draft's direct save shows no review, so this is where a slip in
    Included Ministries is seen (#4054). It compares the change with the
    version it was made on, so a repeat of the same save says the same. A
    Ministry gone from ParishSoft keeps its last known name, as in the list
    itself; one with no known name is "Unavailable Ministry", never a number
    (#1123).

    It only informs: a read that fails leaves it out, so that Change status
    still says the change was applied. The savepoint keeps the caller's
    transaction usable after a failed query.
    """
    if status.state != "applied":
        return None
    try:
        with transaction.atomic():
            lists = _ministry_lists(status.request_id)
            if lists is None:
                return None
            before, after, document = lists
            known = last_names(
                SnapshotMinistry, configured_organization(document), before ^ after
            )
    except (ConfigError, DatabaseError, LookupError, ValueError):
        debug_swallowed("Changed Ministries unavailable for an applied change")
        return None

    def names(duids):
        """Their display names, as Campaign settings' list words them."""
        return [
            ministry_display_name(duid, known[duid])
            if duid in known
            else _("Unavailable Ministry")
            for duid in duids
        ]

    return ministries_words(names(before - after), names(after - before))


def _email_values(request_id):
    """An applied request's email before and after, or None unless it replaced one.

    A saved email is a new record in place of the old one (``revision_patch``).
    As in ``_ministry_lists``, only such a change loads the version it was made
    on.
    """
    requests = ConfigurationChangeRequest.objects.filter(pk=request_id)
    patch = requests.values_list("patch", flat=True).first()
    rows = [
        item
        for item in (patch if isinstance(patch, list) else ())
        if isinstance(item, dict) and item.get("section") == "content"
    ]
    added = [item["values"] for item in rows if item.get("operation") == "add"]
    removed = {item["id"] for item in rows if item.get("operation") == "remove"}
    if len(added) != 1 or added[0].get("kind") != "email" or not removed:
        return None
    document = requests.select_related("base").get().base.canonical_document
    for row in document["sections"].get("content", []):
        values = row["values"]
        if row["id"] in removed and values["kind"] == "email":
            return values, added[0]
    return None


def plain_text_line(status):
    """That an applied change left an email's hand-written plain text, or None.

    A draft's direct save shows no review, so its saved message reads this
    sentence here (#4400). It only informs, so a read that fails leaves it out,
    as ``ministries_line`` does.
    """
    if status.state != "applied":
        return None
    try:
        with transaction.atomic():
            values = _email_values(status.request_id)
        return PLAIN_TEXT_LEFT if values and plain_text_left(*values) else None
    except (DatabaseError, LookupError, ValueError):
        debug_swallowed("Email plain text unavailable for an applied change")
        return None
