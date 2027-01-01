"""Health endpoint, the page shell's placeholder pages, and whole-page states.

The placeholder pages render inside the production shell (``base.html``)
until each page is built; the whole-page states (not found, server error,
out of date) follow the Sync UI spec's "Common states" and UI-R-003.
"""

import logging

from django.contrib.auth.decorators import login_not_required
from django.db import DatabaseError, connection
from django.http import HttpResponseServerError, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import inplace, maintenance, scheduler
from parishkit.sync.core.models import DEFAULT_DRAIN_MINUTES, CoreSettings
from parishkit.sync.core.shell import PAGES, previous_page
from parishkit.sync.logbook import health as log_health
from parishkit.sync.modules import upgrades
from parishkit.sync.setup.middleware import setup_exempt

__all__ = ["PAGES", "health", "placeholder"]

log = logging.getLogger(__name__)


@login_not_required
@setup_exempt
@never_cache
@require_safe
def health(request):
    """Report liveness for the updater and container checks, with no session.

    It reads (never writes) the database, and it reads a table only a
    migrated database has: a missing file is refused (the database is
    opened ``mode=rw``) and an empty one has no such table, so a lost or
    unmounted data volume fails the check rather than passing on a fresh
    file. It also reports the maintenance barrier, which an update leaves up
    until this check passes, and fails when a module's config upgrade
    failed during the update, so the updater rolls back (modules spec,
    Config upgrades). ``storage`` is ``warning`` while log retention has a
    standing alert (low disk, the size cap), without saying which; it does
    not fail the check. Nor do the steps that run (``scheduler.steps``), nor
    that the scheduler can't tell (``scheduler.unsure``).

    The fields are a contract with every later updater (deployment spec, The
    image's commands for the host, and What the updater does by /health).
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM django_migrations LIMIT 1")
        database = True
        upgraded = not upgrades.failed_during_update()
        storage = log_health.warning()
        setting = CoreSettings.drain_limit()
    except DatabaseError:
        database = upgraded = storage = False
        setting = 60 * DEFAULT_DRAIN_MINUTES
    healthy = database and upgraded
    running, stuck = scheduler.steps()
    return JsonResponse(
        {
            "status": "ok" if healthy else "unavailable",
            "database": database,
            "maintenance": maintenance.active(),
            "config_upgrades": "ok" if upgraded else "failed",
            "storage": "warning" if storage else "ok",
            "steps_running": running,
            "steps_stuck": stuck,
            "steps_unsure": scheduler.unsure(),
            "drain_limit": scheduler.drain_limit() or setting,
        },
        status=200 if healthy else 503,
    )


def placeholder(name, title):
    """Build the placeholder view for one navigation page."""

    @require_safe
    def view(request):
        return render(
            request, "sync/placeholder.html", {"current": name, "title": title}
        )

    view.__name__ = f"{name}_page"
    view.__doc__ = f"Placeholder for the {title} page."
    return view


@never_cache
@require_safe
def csrf_token(request):
    """Give the page a fresh CSRF token for the session it now has.

    Signing in again (in another tab) rotates the CSRF secret, so a form
    opened before that holds a stale token and its save would be refused;
    the CSRF cookie is HttpOnly, so the page cannot read the new one. The
    in-place helper asks here before re-sending (and once more after a
    403). Sign-in is required: without a session the helper's marker gets
    the 401 ``signed_out`` answer from the middleware. The answer is never
    cached and carries no CORS headers, so only this origin's pages can
    read it (the CSP's connect-src keeps it to them too). It is not a
    passive read: asking for a token is something the person did.
    """
    return JsonResponse({"token": get_token(request)})


@never_cache
@require_safe
def state(request):
    """Tell a page whether changes are paused, for UI-R-013 re-checks.

    A page restored from the back/forward cache, or one showing the barrier,
    asks this with a passive read and marks or unmarks its controls and
    banner. ``maintenance`` is ``null`` while the barrier is down, else the
    words the page needs: ``refusal`` (beside each control), and the
    banner's ``message`` and ``reason`` as ``base.html`` renders them.
    """
    return JsonResponse({"maintenance": maintenance.state()})


@login_not_required
def page_not_found(request, exception, template_name=None):
    """``handler404``: a not-found page in Sync's frame (UI-R-003).

    The page repeats nothing from the address. The in-place helper gets a
    JSON refusal instead, which it shows on the control's status line.
    """
    if inplace.is_script_request(request):
        return inplace.refuse(
            request, 404, "not_found", "This no longer exists; someone deleted it."
        )
    return render(request, "sync/404.html", {"title": "Page not found"}, status=404)


FALLBACK_500 = (
    "Something went wrong. Try again in a moment; if it keeps happening, "
    "tell your IT administrator."
)


@login_not_required
def server_error(request, template_name=None):
    """``handler500``: a server-error page in Sync's frame (UI-R-003).

    The template needs only ``title``; the shell's context processor
    tolerates a request without a user or a database. Should rendering fail
    all the same, a plain sentence is the last resort rather than Django's
    default page, and the failure is logged.
    """
    if inplace.is_script_request(request):
        return inplace.refuse(request, 500, "server_error", FALLBACK_500)
    try:
        return render(
            request, "sync/500.html", {"title": "Something went wrong"}, status=500
        )
    except Exception:
        log.exception("The server-error page could not be rendered")
        return HttpResponseServerError(FALLBACK_500, content_type="text/plain")


@login_not_required
def csrf_failure(request, reason="", template_name=None):
    """``CSRF_FAILURE_VIEW``: "This page is out of date" (UI-R-004 wording).

    Nothing was done; the page offers the way back to the page that sent the
    form (``shell.previous_page``). ``reason`` is Django's technical
    explanation and is deliberately not shown.
    """
    message = (
        "Nothing was done: this page sent something the server did not expect, "
        "which usually means the page changed after you opened it. Open the "
        "page again, then try again."
    )
    if inplace.is_script_request(request):
        return inplace.refuse(request, 403, "out_of_date", message)
    return render(
        request,
        "sync/csrf_failure.html",
        {
            "title": "This page is out of date",
            "message": message,
            "back": previous_page(request),
        },
        status=403,
    )
