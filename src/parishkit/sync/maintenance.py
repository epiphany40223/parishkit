"""The maintenance barrier the host-side updater uses during an update.

Deployment spec, Updater steps 4-5: the updater tells the running portal to
enter maintenance mode, then starts the new version still in maintenance
mode, and lifts it only after the health check passes. The signal is a flag
file on the data volume (``SYNC_MAINTENANCE_FILE``): the updater creates it
and removes it, and because it lives on the volume it survives the
container restart between those steps.

The updater may write a short reason into the file (for example "Updating
to version 1.4.0"). Its first line is shown with the barrier's message on
every page and in refused changes; an empty file shows the message alone.

While the file exists:

* every state-changing request (any method other than GET, HEAD or OPTIONS)
  is refused with 503 and "An update is in progress", except views marked
  ``maintenance_exempt`` (signing in and out change no configuration);
* the scheduler starts no new runs: it must check ``active()`` before
  starting one. Draining in-flight steps belongs to the scheduler (#2214)
  and the updater (#2226);
* the health endpoint is still served, and reports the barrier.
"""

from django.conf import settings
from django.http import HttpResponse

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MESSAGE = "An update is in progress. Changes are paused until it finishes."


def active() -> bool:
    """Say whether the maintenance barrier is up (the flag file exists)."""
    path = settings.SYNC_MAINTENANCE_FILE
    return path is not None and path.exists()


# The longest reason shown; the file is written by the host, but a page is
# no place for a long one.
REASON_LENGTH = 200


def reason() -> str | None:
    """Return the reason the updater wrote into the flag file, if any.

    The first non-blank line, without control characters, cut to
    ``REASON_LENGTH``. ``None`` when the barrier is down, the file is empty,
    or it cannot be read (the barrier itself still stands).
    """
    path = settings.SYNC_MAINTENANCE_FILE
    if path is None:
        return None
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            text = handle.read(4096)
    except OSError:
        return None
    for line in text.splitlines():
        line = "".join(ch for ch in line if ch.isprintable()).strip()
        if line:
            return line[:REASON_LENGTH]
    return None


def context(request) -> dict:
    """Template context: ``maintenance`` and its ``reason`` while the barrier is up."""
    if not active():
        return {"maintenance": None}
    return {"maintenance": {"message": MESSAGE, "reason": reason()}}


def maintenance_exempt(view):
    """Mark a view whose POSTs stay allowed during maintenance."""
    view.maintenance_exempt = True
    return view


def refusal() -> HttpResponse:
    """Return the response for a change refused by the barrier."""
    why = reason()
    text = f"{MESSAGE} {why}" if why else MESSAGE
    response = HttpResponse(text, status=503, content_type="text/plain")
    response["Retry-After"] = "60"
    return response


class MaintenanceMiddleware:
    """Refuse state-changing requests while the barrier is up."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        """Refuse a non-safe request to a non-exempt view during maintenance."""
        if request.method in SAFE_METHODS:
            return None
        if getattr(view_func, "maintenance_exempt", False):
            return None
        return refusal() if active() else None
