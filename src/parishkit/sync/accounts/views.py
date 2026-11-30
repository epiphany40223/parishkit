"""Sign-in, sign-out and the provider callback pages."""

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.views.decorators.http import require_GET, require_POST, require_safe

from parishkit.sync import audit, inplace
from parishkit.sync.maintenance import maintenance_exempt

from . import outcomes, signin
from .models import APPEARANCES


@login_not_required
@require_safe
def sign_in(request):
    """The sign-in page, or the notice that sign-in is not set up yet.

    Signing out and an expired session leave a one-shot flag in the
    session; the page shows that outcome once (Sync UI spec, "Sign-in").
    ``reauth=1`` (the credential page's "Sign in again to reveal") makes
    its button start a step-up (``signin.start``).
    """
    current = signin.configured_provider()
    flag = request.session.pop(outcomes.SESSION_KEY, None)
    return outcomes.page(
        request,
        flag if flag in outcomes.FLAGS else None,
        next_url=signin.safe_next(request.GET.get("next")),
        provider=current[0] if current else None,
        unavailable=signin.unavailable(current),
        reauth=signin.wants_reauth(request.GET),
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


@maintenance_exempt
@require_POST
def set_appearance(request):
    """Save the signed-in administrator's appearance; answer for in-place use.

    The page's script applies the choice at once and calls this (a
    CSRF-protected POST with ``appearance`` = device, light or dark, with
    the in-place marker; UI-V-003). As the Sync UI spec's "Appearance"
    says, a stored choice is answered with 204 and never a redirect; the
    refusals are JSON. Sign-in is required like every other page: once the
    session has ended (idle or absolute expiry, or signed out elsewhere)
    the script's request gets the shared 401 ``signed_out`` from
    ``inplace.LoginRequiredMiddleware`` (UI-S-003), so the page shows the
    session-ended notice, and 400 is an unknown value. Django answers a
    missing or stale CSRF token (403) before this runs. Like Sign out, the
    switch keeps working while an update installs (the UI spec's shell
    exempts both from the maintenance lock), so the barrier does not
    refuse it: the choice is the person's own preference, not Sync's data.
    """
    entry = getattr(request.user, "allowlist_entry", None)
    if entry is None:
        # A session whose entry was removed meanwhile: the same answer.
        return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
    value = request.POST.get("appearance")
    if value not in {choice for choice, _ in APPEARANCES}:
        return JsonResponse({"error": "Unknown appearance."}, status=400)
    entry.appearance = value
    entry.save(update_fields=["appearance"])
    audit.record("appearance.set", actor=entry.address, details={"appearance": value})
    return HttpResponse(status=204)
