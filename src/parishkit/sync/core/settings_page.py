"""The Settings page: sign-in provider, administrators, time zone and logs.

Each section is a region of the page (Sync UI spec, "The in-place helper")
that saves in place (UI-R-010): its form posts with ``data-inplace``, and
the answer is the section's own HTML, which the helper swaps in, with the
outcome for the control's status line. A browser posting without the
helper (UI-R-001 makes that a test, not a person) gets the whole page, or
a redirect back to it once saved.

* **Refused** (400): the section comes back with each field marked and an
  error summary (UI-R-015), showing what was submitted, never a secret
  (UI-R-017).
* **Out of date** (409, UI-R-004): every form carries its section's
  ``version`` (a digest of what the section showed). A save based on a
  version that is no longer current is refused, not merged: the provider
  and time zone keep the person's edits and wait for a reload; the
  administrator list shows the current list, with the typed address kept.
* **During an update**: Settings saves are configuration, so the
  maintenance barrier refuses them (503) like any change; the page's
  controls are unavailable with that reason meanwhile (``sync.js``).

The wizard and this page share the change functions (``accounts.changes``
and ``core.changes``), so validation and audit cannot drift apart; changes
are audited with the signed-in administrator as the actor. The issues that
own the other core settings (parish name and logo, the ParishSoft
connection, notifications and mail, updates, concurrent runs) add their
sections; until then the page says they are not available
in this version (UI-R-022).
"""

import functools
from collections.abc import Callable
from typing import NamedTuple

from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.sync import inplace, secrets
from parishkit.sync.accounts import changes
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, KINDS

from . import changes as core_changes
from .models import CoreSettings

TEMPLATE = "sync/settings.html"
# Each section's region id and the template that renders its content.
REGIONS = {
    "provider-region": "sync/settings_provider.html",
    "admins-region": "sync/settings_admins.html",
    "timezone-region": "sync/settings_timezone.html",
    "logs-region": "sync/settings_logs.html",
}
# The element each field's error summary entry links to (UI-R-015).
FIELD_IDS = {
    "kind": "s-kind-google",
    "client_id": "s-client-id",
    "client_secret": "s-secret",
    "tenant_id": "s-tenant",
    "address": "s-admin-address",
    "timezone": "s-tz",
    "log_max_age_days": "s-log-age",
    "log_size_cap_mb": "s-log-cap",
    "audit_max_age_days": "s-audit-age",
}
REFUSED = "Not saved: fix the problem above, then save again."
# A refusal about no one field (the last administrator, a gone address).
NOTHING_DONE = "Nothing was changed."
OUT_OF_DATE = "Not saved: this page is out of date."


def provider_version() -> str:
    """The provider section's version: the provider as saved (any save, a
    new secret alone included, moves its change time)."""
    return inplace.fingerprint(changes.saved_provider())


def admins_version() -> str:
    """The administrators section's version: which addresses are on the
    list (a first sign-in's binding is not a change to it)."""
    return inplace.fingerprint(changes.saved_allowlist())


def timezone_version() -> str:
    """The time zone section's version: the zone as saved."""
    return inplace.fingerprint(core_changes.saved_timezone())


def logs_version() -> str:
    """The Logs section's version: log retention's limits as saved."""
    return inplace.fingerprint(core_changes.saved_retention())


class Section(NamedTuple):
    """One section: how to compute its version, and the fields a refusal
    shows as submitted (never the secret, UI-R-017)."""

    version: Callable[[], str]
    fields: tuple[str, ...]


SECTIONS = {
    "provider": Section(provider_version, ("kind", "client_id", "tenant_id")),
    "admins": Section(admins_version, ("address",)),
    "timezone": Section(timezone_version, ("timezone",)),
    "logs": Section(logs_version, tuple(core_changes.RETENTION)),
}


def me(request) -> AllowlistEntry | None:
    """The signed-in administrator's entry, or ``None`` once a change ended
    their own session (their entry removed, or its binding reset)."""
    return AllowlistEntry.objects.filter(
        user_id=request.user.pk, user__isnull=False
    ).first()


def form_state(name: str, outcome: dict | None) -> dict:
    """One section's form: its version, values, marks and summary.

    ``outcome`` is set only for the section just acted on: its ``errors``
    (field to message), the ``posted`` values to show instead of the saved
    ones, and whether it was ``stale`` (out of date). A row action's
    ``draft`` is the address typed in Add but not added yet, which the
    swapped-in section shows again.

    A refused form keeps the version it was ``checked`` against (UI-R-004):
    it still shows the person's edits, so if someone else saved after the
    check, correcting the error must be refused as out of date rather than
    overwrite that save under a newer version.
    """
    outcome = outcome or {}
    errors = outcome.get("errors", {})
    return {
        "version": outcome.get("checked") or SECTIONS[name].version(),
        "errors": errors,
        "summary": [
            {"href": f"#{FIELD_IDS[key]}", "id": FIELD_IDS[key], "text": text}
            for key, text in errors.items()
            if key in FIELD_IDS
        ],
        # A refusal that is not about one field (the last administrator,
        # an address someone else removed meanwhile).
        "general": [text for key, text in errors.items() if key not in FIELD_IDS],
        "posted": outcome.get("posted"),
        "stale": outcome.get("stale", False),
        "signed_out": outcome.get("signed_out", False),
        "draft": outcome.get("draft", ""),
    }


def context(request, acted: str | None = None, **outcome) -> dict:
    """The page's context; ``acted`` names the section ``outcome`` is for."""
    forms = {
        name: form_state(name, outcome if name == acted else None) for name in SECTIONS
    }
    provider = IdentityProvider.current()
    posted = forms["provider"]["posted"] or {}
    kind = posted.get("kind") if posted.get("kind") in KINDS else None
    redirect_uris = {
        name: request.build_absolute_uri(
            reverse("openid_connect_callback", args=[name])
        )
        for name in KINDS
    }
    kind = kind or (provider.kind if provider else GOOGLE)
    entries = list(AllowlistEntry.objects.order_by("address"))
    mine = me(request)
    saved_zone = CoreSettings.load().zone
    zone = (forms["timezone"]["posted"] or {}).get("timezone", saved_zone)
    return {
        "title": "Settings",
        "current": "settings",
        "forms": forms,
        "provider": provider,
        "kind": kind,
        "client_id": posted.get(
            "client_id", provider.client_id if provider else ""
        ).strip(),
        "tenant_id": posted.get(
            "tenant_id", provider.tenant_id if provider else ""
        ).strip(),
        "secret_set": secrets.readable(IdentityProvider.CLIENT_SECRET),
        "redirect_uris": redirect_uris,
        "redirect_uri": redirect_uris[kind],
        "google": GOOGLE,
        "entra": ENTRA,
        "admins": [
            {"entry": entry, "me": mine is not None and entry.pk == mine.pk}
            for entry in entries
        ],
        "last": len(entries) == 1,
        "address": (forms["admins"]["posted"] or {}).get(
            "address", forms["admins"]["draft"]
        ),
        "zone_groups": core_changes.zone_groups(),
        "timezone": zone,
        "retention_fields": retention_fields(forms["logs"]),
    }


# The Logs section's fields: (posted name, label, help). Each help line says
# what happens when the limit is reached (logging spec, Retention).
RETENTION_FIELDS = (
    (
        "log_max_age_days",
        "Keep logs for (days)",
        "Logs older than this are deleted. The default is 90 days.",
    ),
    (
        "log_size_cap_mb",
        "Size limit (MB)",
        "When everything Sync stores reaches this size, its oldest logs are "
        "deleted to make room. At least 100 MB; the default is 1,024 MB (1 GB).",
    ),
    (
        "audit_max_age_days",
        "Keep audit records for (days)",
        "Audit records older than this are deleted; nothing else removes them. "
        "The default is 730 days (two years).",
    ),
)


def retention_fields(form: dict) -> list[dict]:
    """The Logs section's fields with their values (as typed after a
    refusal, else as saved) and errors."""
    values = form["posted"] or core_changes.saved_retention()
    return [
        {
            "name": name,
            "id": FIELD_IDS[name],
            "label": label,
            "help": help_text,
            "value": values.get(name, ""),
            "error": form["errors"].get(name, ""),
        }
        for name, label, help_text in RETENTION_FIELDS
    ]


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


def act(request, name: str, change, saved, *, keeps_draft=False) -> object:
    """Run one section's change and answer with the section (or the page).

    ``change(who)`` makes the change and returns its refusal (field to
    message; empty when saved); ``saved()`` returns the status words for a
    saved change. The version check and the change share one transaction
    (SQLite's write lock), so nothing can land between them.

    ``keeps_draft``: the action (Remove, Unlink account) swaps the whole
    administrators section, Add's field included, so its form sends the
    address typed there (``settings.js`` copies it) and the answer shows it
    again, whatever the outcome; nothing typed is lost (UI-R-010).
    """
    posted = {key: request.POST.get(key, "") for key in SECTIONS[name].fields}
    submitted = request.POST.get("version", "")
    with transaction.atomic():
        # Who may act is re-read under the write lock too: this request was
        # let in before it waited for the lock, and a Remove or Unlink that
        # landed meanwhile ended its session without changing this
        # section's version. Then nothing is changed.
        mine = me(request)
        if mine is None or not mine.bound:
            return refuse_signed_out(request)
        stale = submitted != SECTIONS[name].version()
        errors = {} if stale else change(mine.address)
    if stale or errors:
        # An out-of-date administrator list shows the current list, with
        # the typed address kept, so a retry needs no reload; the other
        # sections keep the person's edits and wait for one.
        return answer(
            request,
            name,
            status=409 if stale else 400,
            status_text=refusal_words(stale, errors),
            errors=errors,
            posted=posted,
            stale=stale,
            # Verified current inside the transaction; the answer renders
            # after it, when another save may already have landed.
            checked=None if stale else submitted,
        )
    signed_out = me(request) is None
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(reverse("sync:settings"), status=303)
    text = saved()
    if signed_out:
        text += " You are signed out now: sign in again to go on."
    draft = request.POST.get("address", "") if keeps_draft else ""
    return answer(request, name, status_text=text, signed_out=signed_out, draft=draft)


def refuse_signed_out(request):
    """Refuse an action whose administrator was removed or unlinked: the
    helper's 401 ``signed_out`` (its "Your session ended" warning, edits
    kept), or sign-in for a browser posting the form itself."""
    if inplace.is_script_request(request):
        return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
    return redirect_to_login(reverse("sync:settings"))


def refusal_words(stale: bool, errors: dict) -> str:
    """The status line's words for a refused action."""
    if stale:
        return OUT_OF_DATE
    return REFUSED if set(errors) & set(FIELD_IDS) else NOTHING_DONE


def answer(request, name: str, *, status=200, status_text=None, **outcome):
    """The section's region (in place) or the whole page, after an action."""
    return inplace.respond(
        request,
        TEMPLATE,
        context(request, name, **outcome),
        regions=REGIONS,
        status=status,
        status_text=status_text,
    )


@require_safe
def settings_page(request):
    """Show the Settings page (or, for the helper, one section of it)."""
    return inplace.respond(request, TEMPLATE, context(request), regions=REGIONS)


@section
def provider(request):
    """Change the sign-in provider or its client secret.

    A new provider, client ID or tenant signs everyone out (bindings
    reset); a new secret alone keeps everyone signed in.
    """
    before = IdentityProvider.current()

    def saved():
        """Say whether everyone stays signed in."""
        after = IdentityProvider.current()
        same = before is not None and (
            before.kind,
            before.client_id,
            before.tenant_id,
        ) == (after.kind, after.client_id, after.tenant_id)
        if same:
            return "Saved. Everyone stays signed in."
        return "Saved. Every administrator signs in again with the new provider."

    return act(
        request,
        "provider",
        lambda who: changes.set_provider(request.POST, actor=who),
        saved,
    )


@section
def add_administrator(request):
    """Put an address on the administrator list."""
    typed = request.POST.get("address", "")
    return act(
        request,
        "admins",
        lambda who: changes.add_entry(typed, actor=who),
        lambda: "Added. They can sign in now.",
    )


@section
def remove_administrator(request, entry_id):
    """Take an address off the list (never the last one)."""
    return act(
        request,
        "admins",
        lambda who: changes.remove_entry(entry_id, actor=who),
        lambda: "Removed. That address can no longer sign in.",
        keeps_draft=True,
    )


@section
def reset_administrator(request, entry_id):
    """Unlink the account bound to an address (it links at its next sign-in)."""
    return act(
        request,
        "admins",
        lambda who: changes.reset_entry(entry_id, actor=who),
        lambda: "Unlinked. The next account that signs in with it is linked.",
        keeps_draft=True,
    )


@section
def timezone(request):
    """Change the parish time zone."""
    zone = request.POST.get("timezone", "")
    return act(
        request,
        "timezone",
        lambda who: core_changes.set_timezone(zone, actor=who),
        lambda: f"Saved. Schedules run in {core_changes.zone_label(zone)} time.",
    )


@section
def logs(request):
    """Change log retention's limits (logging spec, Retention)."""
    return act(
        request,
        "logs",
        lambda who: core_changes.set_retention(request.POST, actor=who),
        lambda: (
            "Saved. Retention uses these limits from its next pass, within the hour."
        ),
    )
