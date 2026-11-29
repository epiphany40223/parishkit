"""Health endpoint and the placeholder page shell.

The visual design belongs to #2436; these views render minimal, unstyled
placeholders so the routes, sign-in requirement and maintenance barrier can
be built and tested now.
"""

from django.contrib.auth.decorators import login_not_required
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import maintenance

# (URL name, page title) for each page in the navigation, in menu order.
PAGES = (
    ("dashboard", "Dashboard"),
    ("modules", "Modules"),
    ("runs", "Runs"),
    ("logs", "Logs"),
    ("audit", "Audit"),
    ("credentials", "Credentials"),
    ("settings", "Settings"),
    ("about", "About"),
)


@login_not_required
@never_cache
@require_safe
def health(request):
    """Report liveness for the updater and container checks, with no session.

    It reads (never writes) the database, and it reads a table only a
    migrated database has: a missing file is refused (the database is
    opened ``mode=rw``) and an empty one has no such table, so a lost or
    unmounted data volume fails the check rather than passing on a fresh
    file. It also reports the maintenance barrier, which an update leaves up
    until this check passes.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM django_migrations LIMIT 1")
        database = True
    except DatabaseError:
        database = False
    return JsonResponse(
        {
            "status": "ok" if database else "unavailable",
            "database": database,
            "maintenance": maintenance.active(),
        },
        status=200 if database else 503,
    )


def placeholder(name, title):
    """Build the placeholder view for one navigation page."""

    @require_safe
    def view(request):
        return render(
            request,
            "sync/placeholder.html",
            {"pages": PAGES, "current": name, "title": title},
        )

    view.__name__ = f"{name}_page"
    view.__doc__ = f"Placeholder for the {title} page (design: #2436)."
    return view


@login_not_required
@require_safe
def sign_in(request):
    """Placeholder sign-in page; identity providers arrive with sign-in."""
    return render(request, "sync/sign_in.html", {"title": "Sign in"})
