"""The Credentials page's actions: Add, Replace, Delete and Reveal (#2213 5b).

Sync UI spec "Credentials"; credential-store spec "Display and reveal".
Only module credentials (a kind in ``secrets.kinds.KINDS``) have them; a
secret with no module kind (the sign-in client secret, one Sync keeps for
itself) has no page and no action here, ever.

* **Add** (``/credentials/add/``, then ``/credentials/add/<kind>/``) and
  **Replace** (``/credentials/<name>/replace/``) are pages of their own,
  as in the prototype, with one form built from the kind's fields
  (``kinds.Field``). They save in place (UI-R-010), like Settings: the
  form's region comes back refused (400, each field marked, UI-R-015), out
  of date (409, UI-R-004: Replace based on a credential replaced or deleted
  meanwhile; the typed non-secret fields are kept) or saved (Add: a notice
  linking to the new credential; Replace: the form again, with the new
  fingerprint on the status line). A secret field is a password input
  that is never filled back in, whatever the outcome (UI-R-017). Saves go
  through ``credentials.save``, which runs the kind's provider check: a
  failed check refuses the save and keeps the old value.
* **The credential's own page** (``/credentials/<name>/``): its facts as
  the Stored table shows them, the slots it fills, Reconnect (a kind with
  a connect flow), Replace, Delete and Reveal.
* **Delete** (a POST from the Stored table or the credential's page) asks
  first in a dialog naming the slots it would empty, and answers with the
  region it came from (``stored-region`` or ``credential-region``). It is
  refused (400) while an owner that is on uses the credential, and out of
  date (409) when the credential or its slots changed since the dialog
  was drawn; either way the dialog comes back open saying so.
* **Reveal** (a POST from the credential's page only) answers the helper
  with JSON holding the value, ``no-store``, and only within 5 minutes of
  a fresh authentication at the provider
  (``sessions.reauthenticated_recently``); otherwise the page offers
  "Sign in again to reveal", a link to the sign-in page that starts a
  step-up (``reauth=1``, ``signin.auth_params``) and comes back here.
  Never for an OAuth client: its tokens are never shown.

Every action is audited without a value (``credentials``), and changes are
refused during an update by the maintenance barrier (503).
"""

from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from parishkit.sync import inplace
from parishkit.sync.accounts import sessions
from parishkit.sync.accounts.models import IdentityProvider
from parishkit.sync.accounts.providers import ENTRA
from parishkit.sync.secrets import credentials, slots
from parishkit.sync.secrets.kinds import KINDS

from . import credentials_page
from .settings_page import me

FORM_TEMPLATE = "sync/credential_form.html"
FORM_REGIONS = {"form-region": "sync/credential_form_region.html"}
PAGE_TEMPLATE = "sync/credential.html"
PAGE_REGIONS = {"credential-region": "sync/credential_region.html"}
# How long a revealed value stays on the page before sync.js hides it.
REVEAL_SECONDS = 60
# Why Reveal stays closed after a step-up whose provider gave no fresh
# ``auth_time`` (``sessions.step_up``); the sign-in itself went through.
UNCONFIRMED = (
    "Your sign-in provider didn't confirm a fresh sign-in, so Reveal is "
    "unavailable. Use Replace to set a new value."
)
# Said after UNCONFIRMED on a Microsoft Entra install: Entra puts
# ``auth_time`` in the ID token only when the app registration asks for
# that optional claim (Settings' sign-in provider section says how).
ENTRA_HINT = (
    "On Microsoft Entra, the app registration may need the auth_time "
    "optional claim: in the Microsoft Entra admin center, under Token "
    "configuration, add the ID token's auth_time claim, then sign in again."
)
# One short help line per field that needs one (UI-R-005).
HELP = {
    "key_json": "Paste the whole JSON key file you downloaded from Google Cloud.",
    "subject": "The Google Workspace account it works on behalf of.",
    "token": "It starts with “xoxb-” (bot) or “xoxp-” (user).",
}
REFUSED = "Not saved: fix the problem above, then save again."
OUT_OF_DATE = "Not saved: this page is out of date."
NOT_DELETED = "Not deleted."
DELETE_OUT_OF_DATE = "Not deleted: this page is out of date."


def module_credential(name: str) -> credentials.Stored:
    """The module credential called ``name``, or 404 (none, or no module kind)."""
    item = credentials.stored(name)
    if item is None or item.kind not in KINDS:
        raise Http404
    return item


def form_version(item: credentials.Stored | None) -> str:
    """What a Replace form was based on (UI-R-004): when it was last set."""
    return inplace.fingerprint(item.set_at) if item else ""


def field_id(name: str) -> str:
    """A form field's element id (the label's is ``cf-label``)."""
    return f"cf-{name}"


def form_context(request, kind, item=None, *, posted=None, errors=None, **outcome):
    """The Add or Replace page's context.

    ``posted`` is what a refused form sent: its label and non-secret fields
    come back, never a secret. Otherwise Replace starts from the stored
    label and non-secret fields (``Kind.shown``). ``outcome``: ``stale`` (out
    of date), ``gone`` (deleted meanwhile) or ``added`` (the new credential).
    """
    errors = errors or {}
    values = posted
    if values is None:
        values = {"label": item.label} if item else {}
        values |= credentials.shown_fields(item.name) if item else {}
    ids = {"label": field_id("label")} | {f.name: field_id(f.name) for f in kind.fields}
    return {
        "title": f"Replace {item.label}"
        if item
        else f"Add {credentials_page.article(kind.label)}",
        "current": "credentials",
        "kind": kind,
        "item": item,
        "version": form_version(item),
        "label": values.get("label", ""),
        "max_label": credentials.MAX_LABEL,
        "fields": [
            {
                "field": field,
                "id": ids[field.name],
                # UI-R-017: a secret is never sent back to the browser.
                "value": "" if field.secret else values.get(field.name, ""),
                "help": HELP.get(field.name, ""),
                "error": errors.get(field.name, ""),
            }
            for field in kind.fields
        ],
        "label_error": errors.get(credentials.LABEL, ""),
        "summary": [
            {"href": f"#{ids[key]}", "id": ids[key], "text": text}
            for key, text in errors.items()
            if key in ids
        ],
        # Refusals about no one field: the provider check, the keyring.
        "general": [text for key, text in errors.items() if key not in ids],
        **outcome,
    }


def form_answer(request, kind, item=None, *, status=200, words=None, **outcome):
    """The form's region (in place) or the whole Add or Replace page."""
    return inplace.respond(
        request,
        FORM_TEMPLATE,
        form_context(request, kind, item, **outcome),
        regions=FORM_REGIONS,
        status=status,
        status_text=words,
    )


def signed_out(request, back: str):
    """The helper's 401 ``signed_out``, or sign-in for a browser's own POST."""
    if inplace.is_script_request(request):
        return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
    from django.contrib.auth.views import redirect_to_login

    return redirect_to_login(back)


def submit(request, kind, item=None):
    """Save an Add or Replace form and answer it (see the module doc).

    The version check runs first, so an out-of-date Replace never reaches
    the provider check, and ``credentials.save`` checks it again inside its
    write transaction (``based_on``).
    """
    back = request.path
    mine = me(request)
    if mine is None or not mine.bound:
        return signed_out(request, back)
    names = [field.name for field in kind.fields]
    fields = {name: request.POST.get(name, "") for name in names}
    posted = {"label": request.POST.get("label", "")} | {
        f.name: fields[f.name] for f in kind.fields if not f.secret
    }
    if item is not None and request.POST.get("version", "") != form_version(item):
        errors = {credentials.STALE: credentials.REPLACED}
    else:
        name, errors = credentials.save(
            kind.name,
            fields,
            label=posted["label"],
            actor=mine.address,
            name=item.name if item else None,
            based_on=item.set_at if item else None,
        )
    if errors:
        if credentials.STALE in errors or credentials.GONE in errors:
            # UI-R-004: the current credential under its current version,
            # with what was typed kept (secrets aside); or, deleted, none.
            current = credentials.stored(item.name) if item else None
            return form_answer(
                request,
                kind,
                current,
                status=409,
                words=OUT_OF_DATE,
                posted=posted,
                stale=current is not None,
                gone=current is None,
            )
        return form_answer(
            request, kind, item, status=400, words=REFUSED, posted=posted, errors=errors
        )
    saved = credentials.stored(name)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(reverse("sync:credential", args=[name]), status=303)
    if item is None:
        return form_answer(request, kind, words=f"Added “{saved.label}”.", added=saved)
    return form_answer(
        request,
        kind,
        saved,
        words=(f"Replaced. New fingerprint {saved.fingerprint}. The next run uses it."),
    )


@require_safe
def add_choose(request):
    """The Add credential page: which kind of credential to add."""
    kinds = [
        {"kind": kind, "url": reverse("sync:credential-add", args=[kind.name])}
        for kind in KINDS.values()
    ]
    return inplace.respond(
        request,
        "sync/credential_add.html",
        {"title": "Add credential", "current": "credentials", "kinds": kinds},
        regions={},
    )


@require_http_methods(["GET", "HEAD", "POST"])
def add(request, kind):
    """Add a credential of ``kind``: the form, or its save."""
    found = KINDS.get(kind)
    if found is None:
        raise Http404
    if request.method == "POST":
        return submit(request, found)
    return form_answer(request, found)


@require_http_methods(["GET", "HEAD", "POST"])
def replace(request, name):
    """Replace credential ``name``: the form, or its save.

    A save for a credential deleted since the form loaded is out of date
    (409): the region says so (a browser's own POST goes to Credentials).
    """
    if request.method == "POST" and credentials.stored(name) is None:
        if not inplace.is_script_request(request):
            return HttpResponseRedirect(reverse("sync:credentials"), status=303)
        return inplace.respond(
            request,
            FORM_TEMPLATE,
            {"gone": True},
            regions=FORM_REGIONS,
            status=409,
            status_text=OUT_OF_DATE,
        )
    item = module_credential(name)
    if request.method == "POST":
        return submit(request, KINDS[item.kind], item)
    return form_answer(request, KINDS[item.kind], item)


def unconfirmed_hint() -> str:
    """ENTRA_HINT when the sign-in provider is Microsoft Entra, else nothing."""
    provider = IdentityProvider.current()
    return ENTRA_HINT if provider is not None and provider.kind == ENTRA else ""


def reveal_state(request, item: credentials.Stored) -> dict:
    """The credential page's Reveal panel: which step, and why not.

    ``reason`` is set when Reveal is unavailable for good (UI-R-013): an
    OAuth client (its tokens are never shown) or an unreadable record.
    Otherwise ``recent`` picks the first step: "Reveal" within 5 minutes of
    a step-up's fresh authentication, else "Sign in again to reveal", a
    link to the sign-in page (``sign_in``) with ``unconfirmed`` saying why
    when the last step-up's provider confirmed no fresh sign-in (and,
    on Microsoft Entra, ``hint`` saying what the app registration may
    need).
    """
    kind = KINDS[item.kind]
    reason = ""
    if not kind.revealable:
        reason = (
            "OAuth credentials can't be revealed; use Replace to change the "
            "client secret."
        )
    elif item.fingerprint is None:
        reason = credentials.UNREADABLE
    back = {"next": reverse("sync:credential", args=[item.name]), "reauth": "1"}
    unconfirmed = sessions.reauth_unconfirmed(request)
    return {
        "reason": reason,
        "recent": sessions.reauthenticated_recently(request),
        "reauthenticated_at": sessions.reauthenticated_at(request),
        "unconfirmed": UNCONFIRMED if unconfirmed else "",
        "hint": unconfirmed_hint() if unconfirmed else "",
        # The sign-in page checks next again (``signin.safe_next``).
        "sign_in": f"{reverse('sync:sign-in')}?{urlencode(back)}",
        "what": kind.label,
        "seconds": REVEAL_SECONDS,
    }


def credential_context(request, item, outcome: dict | None = None) -> dict:
    """The credential's own page: facts, slots, actions and Reveal.

    ``outcome`` is a Delete answer's (see ``credentials_page.delete_state``):
    ``deleted`` replaces the page's region with a notice.
    """
    outcome = outcome or {}
    if item is None:
        return {"title": outcome.get("label", ""), "current": "credentials", **outcome}
    used = slots.uses().get(item.name, [])
    return {
        "title": item.label,
        "current": "credentials",
        "item": item,
        "uses": [
            {"use": use, "words": credentials_page.owner_words(use)} for use in used
        ],
        "delete": credentials_page.delete_state(item, used, outcome),
        "connect": credentials.connect_url(item.name),
        "reveal": reveal_state(request, item),
        "region": "credential-region",
    }


@require_safe
def credential(request, name):
    """The credential's own page (or, for the helper, its region)."""
    item = module_credential(name)
    # "Sign in again to reveal" is a link to the sign-in page, so this page
    # keeps ``form-action 'self'`` (UI-S-001; ``parishkit.sync.csp``).
    return inplace.respond(
        request, PAGE_TEMPLATE, credential_context(request, item), regions=PAGE_REGIONS
    )


def delete_answer(request, name, *, status, words, outcome):
    """A Delete's answer: the region it came from, or the Credentials page.

    From the credential's page (``credential-region``), a deleted or gone
    credential's region becomes a notice linking back to the Credentials
    page; otherwise the Stored credentials region (with the Slots region
    beside it, ``data-inplace-also``), or the whole page for a browser's
    own POST.
    """
    if inplace.region(request) == "credential-region":
        item = credentials.stored(name)
        return inplace.respond(
            request,
            PAGE_TEMPLATE,
            credential_context(request, item, outcome),
            regions=PAGE_REGIONS,
            status=status,
            status_text=words,
        )
    return inplace.respond(
        request,
        credentials_page.TEMPLATE,
        credentials_page.context(request, delete=outcome),
        regions=credentials_page.REGIONS,
        status=status,
        status_text=words,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def delete(request, name):
    """Delete credential ``name`` in place (see the module doc).

    ``credentials.delete`` checks, under its write lock, that the
    credential still exists, that the dialog's version still matches it
    (UI-R-004) and that no owner that is on uses it, and audits each
    refusal; this view turns its answer into words. A GET (sign-in
    returning here) goes to the Credentials page.
    """
    if request.method in {"GET", "HEAD"}:
        return HttpResponseRedirect(reverse("sync:credentials"), status=303)
    mine = me(request)
    if mine is None or not mine.bound:
        return signed_out(request, reverse("sync:credentials"))
    version = request.POST.get("version", "")
    busy = None
    gone = stale = False
    item = credentials.stored(name)
    label = item.label if item else ""
    try:
        unbound = credentials.delete(
            name,
            actor=mine.address,
            unchanged=lambda set_at, used: (
                version == credentials_page.delete_version(set_at, used)
            ),
        )
    except credentials.Gone:
        gone = True
    except credentials.OutOfDate:
        stale = True
    except credentials.InUse as exc:
        busy = exc.uses
    if gone:
        return delete_answer(
            request,
            name,
            status=409,
            words=DELETE_OUT_OF_DATE,
            outcome={"gone": True},
        )
    if stale:
        notice = (
            "This page is out of date: the credential or the slots it fills "
            "changed after you opened it. This dialog shows what Delete does "
            "now; select Delete credential again to delete it."
        )
        return delete_answer(
            request,
            name,
            status=409,
            words=DELETE_OUT_OF_DATE,
            outcome={"name": name, "notice": notice},
        )
    if busy is not None:
        names = list(dict.fromkeys(credentials_page.owner_words(u) for u in busy))
        verb = "uses" if len(names) == 1 else "use"
        notice = (
            f"Nothing was deleted: {credentials_page.join_words(names)} {verb} it now."
        )
        return delete_answer(
            request,
            name,
            status=400,
            words=NOT_DELETED,
            outcome={"name": name, "notice": notice},
        )
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(reverse("sync:credentials"), status=303)
    words = f"Deleted “{label}”."
    if unbound:
        slot_names = ", ".join(use.slot for use in unbound)
        words += f" These slots have no credential now: {slot_names}."
    return delete_answer(
        request,
        name,
        status=200,
        words=words,
        outcome={"deleted": True, "label": label},
    )


@never_cache
@require_POST
def reveal(request, name):
    """Reveal credential ``name``'s value to the helper; audited.

    The value travels only in this answer (JSON for the helper, marked
    ``no-store`` by ``never_cache``, refusals too), never in a page, a
    region or an address; a browser's own POST is sent back to the page
    without it. Nothing here logs the request or the answer.
    """
    back = reverse("sync:credential", args=[name])
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(back, status=303)
    mine = me(request)
    if mine is None or not mine.bound:
        return signed_out(request, back)
    try:
        value = credentials.reveal(
            name, actor=mine.address, recent=sessions.reauthenticated_recently(request)
        )
    except credentials.RevealRefused as exc:
        status = 403 if exc.code == "not_recent" else 400
        words = str(exc)
        if exc.code == "not_recent" and sessions.reauth_unconfirmed(request):
            words = " ".join(filter(None, [UNCONFIRMED, unconfirmed_hint()]))
        return inplace.refuse(request, status, exc.code, words)
    return JsonResponse({"value": value})
