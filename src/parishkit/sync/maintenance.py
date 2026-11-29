"""The maintenance barrier the host-side updater uses during an update.

Deployment spec, Updater steps 4-5: the updater tells the running portal to
enter maintenance mode, then starts the new version still in maintenance
mode, and lifts it only after the health check passes. The signal is a flag
file on the data volume (``SYNC_MAINTENANCE_FILE``): the updater creates it
and removes it, and because it lives on the volume it survives the
container restart between those steps.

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


def maintenance_exempt(view):
    """Mark a view whose POSTs stay allowed during maintenance."""
    view.maintenance_exempt = True
    return view


def refusal() -> HttpResponse:
    """Return the response for a change refused by the barrier."""
    response = HttpResponse(MESSAGE, status=503, content_type="text/plain")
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
