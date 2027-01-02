"""The maintenance barrier the host-side updater uses during an update.

Deployment spec, Updater steps 4-5: the updater tells the running portal to
enter maintenance mode, then starts the new version still in maintenance
mode, and lifts it only after the health check passes. The signal is a flag
file on the data volume (``SYNC_MAINTENANCE_FILE``): the updater creates it
and removes it through ``parishkit-sync maintenance``
(``maintenance_flag``), and because it lives on the volume it survives the
container restart between those steps.

The updater may write a short reason into the file (for example "Updating
to version 1.4.0"). Its first line is shown with the barrier's message on
every page and in refused changes; an empty file shows the message alone.

While the file exists:

* every page shows the barrier as a status notice (UI-R-022: the spinner
  for work in progress, with the message and the reason);
* every state-changing request (any method other than GET, HEAD or OPTIONS)
  is refused with 503, except views marked ``maintenance_exempt`` (signing
  in and out change no configuration). A page's form gets the refusal as a
  whole-page state in Sync's frame (UI-R-003); the in-place helper gets a
  JSON refusal it shows on the control's status line, in the words of the
  UI spec's "unavailable while an update installs" state;
* the scheduler starts no new runs: it must check ``active()`` before
  starting one. Draining in-flight steps belongs to the scheduler (#2214)
  and the updater (#2226);
* the health endpoint is still served, and reports the barrier.
"""

from django.conf import settings
from django.shortcuts import render

from parishkit.sync import inplace, maintenance_flag
from parishkit.sync.core.shell import previous_page
from parishkit.sync.maintenance_flag import REASON_LENGTH

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# The same words for an update and for a repair by the installer, which raises the
# barrier too. The reason in the flag file says which it is.
TITLE = "Sync is being updated or repaired"
MESSAGE = f"{TITLE}. Changes are paused until that is finished."
# What a refused change is told (the UI spec's states.html wording, with
# the flag file's reason in place of its "update 1.4.0" example).
REFUSAL = "Changes are paused while Sync is being updated or repaired."


def active() -> bool:
    """Say whether the maintenance barrier is up (the flag file exists)."""
    path = settings.SYNC_MAINTENANCE_FILE
    return path is not None and maintenance_flag.up(path)


def reason() -> str | None:
    """Return the reason the updater wrote into the flag file, if any.

    The first non-blank line, without control characters, cut to
    ``REASON_LENGTH``. ``None`` when the barrier is down, the file is empty,
    or it cannot be read (the barrier itself still stands).
    """
    path = settings.SYNC_MAINTENANCE_FILE
    if path is None:
        return None
    for line in maintenance_flag.read(path).splitlines():
        line = "".join(ch for ch in line if ch.isprintable()).strip()
        if line:
            return line[:REASON_LENGTH]
    return None


def context(request) -> dict:
    """Template context while the barrier is up: ``maintenance`` with the
    banner's ``message`` and ``reason``, and the ``refusal`` sentence the
    shell renders as ``data-maintenance`` on ``<body>`` so sync.js can make
    every change control unavailable with that reason (UI-R-013)."""
    if not active():
        return {"maintenance": None}
    return {
        "maintenance": {
            "message": MESSAGE,
            "reason": reason(),
            "refusal": refusal_text(),
        }
    }


def state() -> dict | None:
    """The barrier as a passive state read reports it (UI-R-013 re-checks).

    ``None`` while it is down, else the words a page needs: ``refusal``
    (beside each control) and the banner's ``message`` and ``reason`` as
    ``base.html`` renders them. The signed-in pages' ``/session/state`` and
    the setup pages' ``/setup/state`` both answer with it.
    """
    if not active():
        return None
    return {"refusal": refusal_text(), "message": MESSAGE, "reason": reason()}


def maintenance_exempt(view):
    """Mark a view whose POSTs stay allowed during maintenance."""
    view.maintenance_exempt = True
    return view


def refusal_text() -> str:
    """The sentence a refused change is told, with the reason if there is one."""
    why = reason()
    return f"{REFUSAL[:-1]} ({why})." if why else REFUSAL


def refusal(request):
    """Return the 503 response for a change refused by the barrier.

    The in-place helper gets JSON it shows beside the control; a form posted
    by the browser itself gets the whole-page state, with a way back to the
    page it came from (``shell.previous_page``).
    """
    text = refusal_text()
    if inplace.is_script_request(request):
        response = inplace.refuse(request, 503, "maintenance", text)
    else:
        response = render(
            request,
            "sync/maintenance.html",
            {
                "title": TITLE,
                "refusal": text,
                "back": previous_page(request),
            },
            status=503,
        )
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
        return refusal(request) if active() else None
