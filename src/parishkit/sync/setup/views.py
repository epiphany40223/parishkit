"""The setup wizard: reached only with the one-time setup token.

``/setup/`` asks for the token. A correct, unclaimed token is claimed by
that browser (see ``tokens``), which then walks the steps for the token's
scope with Next and Back:

* first-run setup: identity provider, first administrator, key escrow,
  timezone, finish;
* a token issued by host recovery after setup: identity provider, finish.

Each step saves when Next is pressed, so a step can be revisited, but a
step opens only once every earlier step has been completed in this
session. Finishing invalidates the token, records that setup has
finished (which opens sign-in) and sends the browser to sign in.

Wrong tokens are logged, not audited: anyone can send them, and the audit
trail is append-only. Pages are minimal and unstyled until #2436.
"""

import logging
import zoneinfo

from django.contrib.auth.decorators import login_not_required
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from parishkit.sync import audit, secrets
from parishkit.sync.accounts.identity import normalize_address
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, KINDS, valid_tenant_id
from parishkit.sync.core.models import CoreSettings

from . import tokens
from .middleware import setup_exempt
from .models import IDENTITY, SETUP

LOGGER = logging.getLogger(__name__)
ACTOR = "setup wizard"
DONE = "sync_setup_done"

STEPS = {
    SETUP: ("provider", "administrator", "escrow", "timezone", "finish"),
    IDENTITY: ("provider", "finish"),
}
TITLES = {
    "provider": "Identity provider",
    "administrator": "First administrator",
    "escrow": "Key escrow",
    "timezone": "Parish timezone",
    "finish": "Finish setup",
}


def step_url(name: str) -> str:
    """The address of one wizard step."""
    return reverse("sync:setup-step", args=[name])


def page(request, template: str, context: dict, status: int = 200):
    """Render a wizard page (no navigation: the visitor is not signed in)."""
    return render(request, template, context, status=status)


@login_not_required
@setup_exempt
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def enter(request):
    """Ask for the setup token; a correct one opens the wizard here."""
    token = tokens.claimed(request)
    if token is not None:
        return HttpResponseRedirect(step_url(STEPS[token.scope][0]))
    context = {"title": "Setup", "finished": CoreSettings.setup_finished()}
    if request.method == "POST":
        token = tokens.claim(request, request.POST.get("token", "").strip())
        if token is None:
            LOGGER.info("setup token refused")
            return page(
                request, "sync/setup_enter.html", {**context, "refused": True}, 403
            )
        request.session[DONE] = []
        audit.record("setup.token_claimed", actor=ACTOR, details={"scope": token.scope})
        return HttpResponseRedirect(step_url(STEPS[token.scope][0]))
    return page(request, "sync/setup_enter.html", context)


@login_not_required
@setup_exempt
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def step(request, name):
    """Show one step, or save it and go on when Next is pressed."""
    token = tokens.claimed(request)
    if token is None:
        return HttpResponseRedirect(reverse("sync:setup"))
    steps = STEPS[token.scope]
    if name not in steps:
        raise Http404
    done = request.session.get(DONE, [])
    index = steps.index(name)
    for earlier in steps[:index]:
        if earlier not in done:
            return HttpResponseRedirect(step_url(earlier))

    errors = []
    if request.method == "POST":
        # Re-check the claim and save in one transaction. Sync's SQLite
        # transactions take the write lock when they begin, so host
        # recovery cannot replace the token, and Finish cannot close setup,
        # between this check and the step's changes.
        with transaction.atomic():
            if tokens.claimed(request) is None:
                return HttpResponseRedirect(reverse("sync:setup"))
            errors = SAVE[name](request, token)
        if not errors:
            if name == "finish":
                return HttpResponseRedirect(reverse("sync:sign-in"))
            request.session[DONE] = [*done, name] if name not in done else done
            return HttpResponseRedirect(step_url(steps[index + 1]))
    context = {
        "title": TITLES[name],
        "step": name,
        "number": index + 1,
        "count": len(steps),
        "back": step_url(steps[index - 1]) if index else None,
        "steps": progress(steps, done, name),
        "errors": errors,
        "google": GOOGLE,
        "entra": ENTRA,
        **CONTEXT[name](request),
    }
    return page(request, "sync/setup_step.html", context, 400 if errors else 200)


def progress(steps, done, current) -> list[dict]:
    """Each step's title and state (done, current or to do) for the stepper.

    A step links only when it can be opened: it is done, or every step
    before it is.
    """
    rows, reachable = [], True
    for name in steps:
        rows.append(
            {
                "title": TITLES[name],
                "url": step_url(name) if reachable else None,
                "state": "current"
                if name == current
                else ("done" if name in done else "todo"),
            }
        )
        reachable = reachable and name in done
    return rows


# --- each step: what it shows, and how Next saves it --------------------------


def provider_context(request) -> dict:
    """The current provider (never its secret) and the redirect URIs."""
    return {
        "provider": IdentityProvider.current(),
        "secret_set": secrets.is_set(IdentityProvider.CLIENT_SECRET),
        "redirect_uris": {
            kind: request.build_absolute_uri(
                reverse("openid_connect_callback", args=[kind])
            )
            for kind in KINDS
        },
    }


def save_provider(request, token) -> list[str]:
    """Save the provider; the secret is kept when the field is left empty."""
    kind = request.POST.get("kind", "")
    client_id = request.POST.get("client_id", "").strip()
    tenant_id = request.POST.get("tenant_id", "").strip().lower()
    secret = request.POST.get("client_secret", "").strip()
    errors = []
    if kind not in KINDS:
        errors.append("Choose Google or Microsoft.")
    if not client_id:
        errors.append("Enter the client ID from the provider's app registration.")
    if kind == ENTRA and not valid_tenant_id(tenant_id):
        errors.append(
            "Enter the directory (tenant) ID: the GUID shown on the app "
            "registration's Overview page."
        )
    # A secret belongs to one app registration: it may be kept only while
    # the provider, tenant and client ID stay the same.
    current = IdentityProvider.current()
    same_client = current is not None and (
        current.kind,
        current.client_id,
        current.tenant_id,
    ) == (kind, client_id, tenant_id if kind == ENTRA else "")
    if not secret and not (
        same_client and secrets.is_set(IdentityProvider.CLIENT_SECRET)
    ):
        errors.append(
            "Enter the client secret."
            if current is None
            else "Enter the client secret for this provider and client ID."
        )
    if errors:
        return errors
    # The provider, its secret, any binding resets and the audit record
    # commit together, so a new client is never left with the old secret.
    with transaction.atomic():
        reset = IdentityProvider.configure(kind, client_id, tenant_id)
        if secret:
            secrets.put(IdentityProvider.CLIENT_SECRET, secret)
        audit.record(
            "identity_provider.set",
            actor=ACTOR,
            details={
                "kind": kind,
                "client_id": client_id,
                "tenant_id": tenant_id if kind == ENTRA else "",
                "client_secret_changed": bool(secret),
                "bindings_reset": reset,
            },
        )
    return []


def administrator_context(request) -> dict:
    """The addresses already on the allowlist."""
    return {"entries": AllowlistEntry.objects.order_by("address")}


def save_administrator(request, token) -> list[str]:
    """Add the first administrator (optional once one exists)."""
    typed = request.POST.get("address", "").strip()
    exists = AllowlistEntry.objects.exists()
    if not typed and exists:
        return []
    address = normalize_address(typed)
    if address is None:
        return ["Enter the email address the first administrator signs in with."]
    if not AllowlistEntry.objects.filter(address=address).exists():
        AllowlistEntry.objects.create(address=address, added_by=ACTOR)
        audit.record("allowlist.add", actor=ACTOR, target=address)
    return []


def escrow_context(request) -> dict:
    """The master keys to escrow; none until #2213's credential store."""
    return {"keys": secrets.escrow_keys()}


def save_escrow(request, token) -> list[str]:
    """Require confirmation when there are keys; continue when there are none."""
    keys = secrets.escrow_keys()
    if not keys:
        return []
    if request.POST.get("stored") != "yes":
        return ["Confirm that every key is stored somewhere safe outside Sync."]
    audit.record("setup.escrow_confirmed", actor=ACTOR, details={"keys": len(keys)})
    return []


def timezone_context(request) -> dict:
    """The current timezone and the names to choose from."""
    return {
        "timezone": CoreSettings.load().timezone,
        "timezones": sorted(zoneinfo.available_timezones()),
    }


def save_timezone(request, token) -> list[str]:
    """Save the parish timezone (an IANA name such as America/New_York)."""
    name = request.POST.get("timezone", "").strip()
    if name not in zoneinfo.available_timezones():
        return ["Choose a timezone from the list, such as America/New_York."]
    settings = CoreSettings.load()
    settings.timezone = name
    settings.save()
    audit.record("settings.set", actor=ACTOR, details={"timezone": name})
    return []


def finish_context(request) -> dict:
    """A summary of what setup configured."""
    return {
        "provider": IdentityProvider.current(),
        "entries": AllowlistEntry.objects.order_by("address"),
        "timezone": CoreSettings.load().timezone,
    }


def save_finish(request, token) -> list[str]:
    """Finish: invalidate the token and open sign-in."""
    scope = token.scope
    request.session.pop(DONE, None)
    with transaction.atomic():
        if not tokens.finish(request, token):
            # Host recovery replaced the token after this page was opened.
            return ["This setup token was replaced. Use the new one."]
        if scope == SETUP:
            CoreSettings.load().finish_setup()
        audit.record("setup.finished", actor=ACTOR, details={"scope": scope})
    return []


CONTEXT = {
    "provider": provider_context,
    "administrator": administrator_context,
    "escrow": escrow_context,
    "timezone": timezone_context,
    "finish": finish_context,
}
SAVE = {
    "provider": save_provider,
    "administrator": save_administrator,
    "escrow": save_escrow,
    "timezone": save_timezone,
    "finish": save_finish,
}
