"""Template context for every page: the signed-in administrator's appearance."""

from django.db import DatabaseError

from .models import DEVICE


def appearance(request):
    """Give ``theme`` ("light" or "dark") for ``<html data-theme>``.

    It is ``None`` for "device" and for signed-out pages, so the page then
    follows the browser's own setting. Rendering it on the server means no
    browser storage and no flash of the wrong theme on load. The server-error
    page renders with this too, so a request without a user, or a database
    that cannot be read, simply has no theme.
    """
    user = getattr(request, "user", None)
    try:
        entry = getattr(user, "allowlist_entry", None) if user else None
    except DatabaseError:
        entry = None
    value = entry.appearance if entry is not None else DEVICE
    return {"theme": None if value == DEVICE else value}
