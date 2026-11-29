"""The Settings page: identity provider, administrator list and timezone.

Each section posts its own form (CSRF-protected; the maintenance barrier
refuses it) and the change is audited with the signed-in administrator as
the actor. A saved change returns to the page; a refused one shows the page
again with the section's errors. Minimal and unstyled until #2436, whose
page script will make these controls act in place.

The issues that own the other core settings (notifications, mail, updates,
retention, concurrency, the ParishSoft connection) add their sections.
"""

import functools

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.sync import secrets
from parishkit.sync.accounts import changes
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, KINDS

from . import changes as core_changes
from .models import CoreSettings
from .views import PAGES


def actor(request) -> str:
    """The signed-in administrator's address, for the audit trail."""
    return request.user.allowlist_entry.address


def values(request, errors: dict) -> dict:
    """The form values: saved ones, or what was typed into a refused section.

    A refused section keeps what the administrator typed (never the client
    secret), so a correction does not silently mix the saved provider with
    the new one.
    """
    provider = IdentityProvider.current()
    form = {
        "kind": provider.kind if provider else "",
        "client_id": provider.client_id if provider else "",
        "tenant_id": provider.tenant_id if provider else "",
        "address": "",
        "timezone": CoreSettings.load().zone,
    }
    sections = {
        "provider": ("kind", "client_id", "tenant_id"),
        "administrators": ("address",),
        "timezone": ("timezone",),
    }
    for section in errors:
        for name in sections[section]:
            form[name] = request.POST.get(name, "")
    return form


def show(request, errors=None, status=200):
    """Render the page, with one section's errors if a change was refused."""
    errors = errors or {}
    return render(
        request,
        "sync/settings.html",
        {
            "pages": PAGES,
            "current": "settings",
            "title": "Settings",
            "errors": errors,
            "form": values(request, errors),
            "provider": IdentityProvider.current(),
            "secret_set": secrets.is_set(IdentityProvider.CLIENT_SECRET),
            "redirect_uris": {
                kind: request.build_absolute_uri(
                    reverse("openid_connect_callback", args=[kind])
                )
                for kind in KINDS
            },
            "google": GOOGLE,
            "entra": ENTRA,
            "entries": AllowlistEntry.objects.order_by("address"),
            "me": request.user.allowlist_entry.pk,
            "zone_groups": core_changes.zone_groups(),
        },
        status=status,
    )


def outcome(request, section: str, errors: dict):
    """Back to the page when saved; the page with errors when refused."""
    if errors:
        return show(request, {section: list(errors.values())}, status=400)
    return HttpResponseRedirect(reverse("sync:settings"), status=303)


def section(view):
    """Accept a section's POST; send a GET of its address to the page.

    A section's address can be reached by GET when sign-in returns to it
    after the session ended mid-edit, or when an error page is reloaded.
    """

    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method in {"GET", "HEAD"}:
            return HttpResponseRedirect(reverse("sync:settings"), status=303)
        return view(request, *args, **kwargs)

    return require_http_methods(["GET", "HEAD", "POST"])(wrapper)


@require_safe
def settings_page(request):
    """Show the Settings page."""
    return show(request)


@section
def provider(request):
    """Change the identity provider or its client secret."""
    return outcome(
        request, "provider", changes.set_provider(request.POST, actor=actor(request))
    )


@section
def add_administrator(request):
    """Put an address on the administrator list."""
    errors = changes.add_entry(request.POST.get("address", ""), actor=actor(request))
    return outcome(request, "administrators", errors)


@section
def remove_administrator(request, entry_id):
    """Take an address off the list (never the last one)."""
    errors = changes.remove_entry(entry_id, actor=actor(request))
    return outcome(request, "administrators", errors)


@section
def reset_administrator(request, entry_id):
    """Forget the account bound to an address."""
    errors = changes.reset_entry(entry_id, actor=actor(request))
    return outcome(request, "administrators", errors)


@section
def timezone(request):
    """Change the parish timezone."""
    errors = core_changes.set_timezone(
        request.POST.get("timezone", ""), actor=actor(request)
    )
    return outcome(request, "timezone", errors)
