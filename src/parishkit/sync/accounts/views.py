"""Sign-in, sign-out and the provider callback pages."""

from django.contrib.auth import logout
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST, require_safe

from parishkit.sync.maintenance import maintenance_exempt

from . import signin


@login_not_required
@require_safe
def sign_in(request):
    """Show the sign-in button, or say that sign-in is not set up yet."""
    current = signin.configured_provider()
    return render(
        request,
        "sync/sign_in.html",
        {
            "title": "Sign in",
            "provider": current[0] if current else None,
            "next": signin.safe_next(request.GET.get("next")),
        },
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


@maintenance_exempt
@require_POST
def sign_out(request):
    """End the session (a CSRF-protected POST)."""
    logout(request)
    return HttpResponseRedirect("/sign-in/")
