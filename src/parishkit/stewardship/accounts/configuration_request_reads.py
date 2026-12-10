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

from parishkit.stewardship.campaigns.live_end_date import (
    end_change_author,
    refusal_text,
)

from .configuration_requests import request_status
from .policy import Capability, allows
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
