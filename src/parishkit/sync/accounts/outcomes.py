"""The sign-in page and the outcomes it reports (Sync UI spec, "Sign-in").

There is one sign-in page. Every outcome re-renders it with one notice (an
icon, a title and a body: UI-R-022) and a page title that names the
outcome, so a screen reader announces it on arrival. Of a refused account the
page shows one thing, and only if it isn't on the allowlist: the address that
the person used, so that they know which one to ask for. No other refusal
shows any of it. The wording is the UI spec's prototype
(``docs/specs/sync/ui/prototypes/signin.html``).

Two outcomes are not refusals. Signing out, and a session that ended
(``sessions``), reach the page through a one-shot session flag
(``SESSION_KEY``), which the sign-in view pops, so the notice shows once
and never sits in the address.
"""

from dataclasses import dataclass

from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

from .providers import AUTHORIZATION_ORIGINS, NAMES
from .words import WORDS

SESSION_KEY = "sync_sign_in_notice"
SIGNED_OUT = "signed_out"
EXPIRED = "expired"
# What the sign-in view honours from the flag; anything else is ignored.
FLAGS = (SIGNED_OUT, EXPIRED)

RETRY = "Sign in with a different account"
# When no provider is configured yet, the texts name a generic one.
NO_PROVIDER = "the identity provider"


@dataclass(frozen=True)
class Outcome:
    """How the page reports one outcome."""

    page_title: str
    kind: str  # The notice's colour class: danger, warning, success or info.
    icon: str  # The sprite icon that goes with it (UI-R-022).
    title: str
    body: str  # ``{provider}`` becomes the configured provider's name.
    status: int
    # The sign-in button's words after this outcome; ``None`` keeps the
    # usual "Sign in with <provider>".
    button: str | None = None


OUTCOMES = {
    "not_allowlisted": Outcome(
        "Can't sign in",
        "danger",
        "error",
        "This account can't sign in to Sync",
        "Only people a Sync administrator has added can sign in. Ask one of "
        "them to add it just as it is here, or sign in with a different account.",
        403,
        RETRY,
    ),
    "subject_mismatch": Outcome(
        "Can't sign in: a different account",
        "danger",
        "error",
        "This address belongs to a different account now",
        "The account signing in isn't the one that first used this address, "
        "for example because it was deleted and created again. A Sync "
        "administrator must remove your address and add it back. If you're "
        "the only one, ask your IT administrator to reset it on the server.",
        403,
        RETRY,
    ),
    "provider_error": Outcome(
        "Sign-in didn't finish",
        "warning",
        "warning",
        "Sign-in didn't finish",
        "{provider} didn't confirm who you are, so you aren't signed in. Try again.",
        403,
    ),
    SIGNED_OUT: Outcome(
        "Signed out",
        "success",
        "ok",
        "You're signed out of Sync",
        "You're still signed in to {provider} in this browser. On a shared "
        "computer, sign out of {provider} too.",
        200,
    ),
    EXPIRED: Outcome(
        "Session ended",
        "info",
        "clock",
        "Your session ended",
        "Sync signs you out after 60 minutes without activity, or 12 hours in "
        "all. Sign in to go back to the page you were on.",
        200,
    ),
}


def outcome(reason: str) -> Outcome:
    """The outcome for a refusal reason or a flag.

    The two allowlist refusals and the flags have their own words; every
    other refusal (a cancelled or forged callback, an unreachable provider,
    a bad token) is "Sign-in didn't finish", with nothing more specific
    shown, so a stranger learns nothing from the page about what failed.
    """
    return OUTCOMES.get(reason) or OUTCOMES["provider_error"]


def page(
    request,
    reason: str | None = None,
    *,
    next_url: str,
    provider,
    unavailable: bool = False,
    address: str = "",
):
    """Render the sign-in page, plainly or reporting ``reason``.

    ``provider`` is the configured ``IdentityProvider``, or ``None`` before
    setup, when the card says so instead of offering a button. ``next_url``
    (already checked by ``signin.safe_next``) rides in the form, so a sign-in
    after an outcome still returns to the page the person asked for.
    ``unavailable`` says sign-in is set up but cannot work right now (its
    stored client secret cannot be read), so the card says that instead,
    in place of any refusal's notice (the status stays the refusal's).
    ``address`` is that of an account that isn't on the allowlist, which the
    notice then names. No browser keeps such a page.
    """
    name = NAMES[provider.kind] if provider else NO_PROVIDER
    context = {
        "title": "Sign in",
        "provider": provider,
        "provider_name": name,
        "account_kind": "Microsoft work account"
        if provider and provider.kind == "entra"
        else f"{name} account",
        "button": f"Sign in with {name}",
        "notice": None,
        "next": next_url,
        "unavailable": unavailable,
    }
    status = 200
    if reason and unavailable:
        status = outcome(reason).status
    elif reason:
        found = outcome(reason)
        body = found.body.format(provider=name)
        context.update(
            title=found.page_title,
            notice={
                "kind": found.kind,
                "icon": found.icon,
                "title": found.title,
                "used": WORDS[provider.kind].used if provider and address else "",
                "address": address,
                # The generic provider name may open the sentence.
                "body": body[0].upper() + body[1:],
            },
            button=found.button or context["button"],
        )
        status = found.status
    response = render(request, "sync/sign_in.html", context, status=status)
    if address:
        add_never_cache_headers(response)
    if provider:
        # The button's POST redirects to the provider, and Chromium checks
        # form-action on the whole chain (UI-S-001; ``parishkit.sync.csp``):
        # this page, and only this page, allows that one origin too.
        response.csp_form_action = (AUTHORIZATION_ORIGINS[provider.kind],)
    return response
