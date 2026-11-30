"""Sign-in, sign-out and the provider callback pages."""

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponseRedirect, JsonResponse
from django.views.decorators.http import require_GET, require_POST, require_safe

from parishkit.sync import audit
from parishkit.sync.maintenance import maintenance_exempt

from . import outcomes, signin
from .models import APPEARANCES


@login_not_required
@require_safe
def sign_in(request):
    """The sign-in page, or the notice that sign-in is not set up yet.

    Signing out and an expired session leave a one-shot flag in the
    session; the page shows that outcome once (Sync UI spec, "Sign-in").
    """
    current = signin.configured_provider()
    flag = request.session.pop(outcomes.SESSION_KEY, None)
    return outcomes.page(
        request,
        flag if flag in outcomes.FLAGS else None,
        next_url=signin.safe_next(request.GET.get("next")),
        provider=current[0] if current else None,
    )


@login_not_required
@maintenance_exempt
@require_POST
def start(request):
    """Start sign-in (a CSRF-protected POST, never a link)."""
    return signin.start(request)


@login_not_required
@maintenance_exempt
@require_GET
def callback(request, provider_id):
    """The redirect URI registered with the identity provider."""
    return signin.callback(request, provider_id)


@login_not_required
@maintenance_exempt
@require_POST
def sign_out(request):
    """End the session (a CSRF-protected POST).

    Not behind the sign-in requirement: a Sign out pressed after the
    session has already timed out simply lands on the sign-in page. The
    flag makes that page say "You're signed out of Sync" (UI spec, Sign-in).
    """
    logout(request)
    request.session[outcomes.SESSION_KEY] = outcomes.SIGNED_OUT
    return HttpResponseRedirect("/sign-in/")


@login_not_required
@require_POST
def set_appearance(request):
    """Save the signed-in administrator's appearance; answer for in-place use.

    The page's script applies the choice at once and calls this (a
    CSRF-protected POST with ``appearance`` = device, light or dark). It
    answers with JSON and a status, never a redirect: 200 when saved, 400
    for an unknown value, 403 when not signed in. Django answers a missing
    CSRF token (403) and the maintenance barrier (503) before this runs.
    """
    entry = getattr(request.user, "allowlist_entry", None)
    if not request.user.is_authenticated or entry is None:
        return JsonResponse({"error": "Sign in again to save this."}, status=403)
    value = request.POST.get("appearance")
    if value not in {choice for choice, _ in APPEARANCES}:
        return JsonResponse({"error": "Unknown appearance."}, status=400)
    entry.appearance = value
    entry.save(update_fields=["appearance"])
    audit.record("appearance.set", actor=entry.address, details={"appearance": value})
    return JsonResponse({"appearance": value})
