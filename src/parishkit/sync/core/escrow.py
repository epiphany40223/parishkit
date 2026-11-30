"""The escrow notice: master keys nobody has confirmed saving (#2213).

Escrow is mandatory (credentials spec, "Master key"): a database backup is
useless without its keys. Any key in the keyring without a recorded
escrow (an install that finished setup before escrow was recorded per key,
or a key added on the host some other way) gets a warning notice
(``.notice-warning``) above the content of every signed-in page, which
cannot be dismissed, until an administrator confirms it (Sync UI spec,
"Sync's layer"). The notice shows each key's file path, ID, fingerprint and
the host command that prints it, never the key (UI-S-004).

The notice is a region of the shell (``base.html``) that the in-place
helper swaps (UI-R-010): its form posts here with ``data-inplace``, and the
answer is the region's own HTML. Confirming records escrow for exactly the
keys the notice showed:

* **Refused** (400) without the tickbox (UI-R-015): the tickbox is marked,
  with an error summary at the top of the form.
* **Out of date** (409, UI-R-004): the form carries each key's ID and
  fingerprint; if they no longer match the keys awaiting escrow now (a key
  added, replaced or confirmed in another tab), nothing is recorded and the
  region shows the keys as they are now.
* **During an update**: the confirmation is a change, and only signing in
  and out and the appearance choice are exempt from the maintenance barrier
  (core spec, "Maintenance barrier"), so it is refused (503) like any
  other; the notice stays, with Confirm unavailable and that reason.
* **Confirmed**: the region holds a short success notice, which takes
  focus, and keeps its height until the next page load (``data-inplace-
  hold`` in ``sync.js``), so nothing moves under the pointer (UI-R-011).
  No later page shows the notice for those keys.
"""

from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from parishkit.sync import inplace, secrets

from .shell import previous_page

REGION = "escrow-region"
REGION_TEMPLATE = "sync/escrow_notice.html"
# The whole page a browser posting without the helper gets after a
# refusal (UI-R-001 makes that a test, not a person).
TEMPLATE = "sync/escrow.html"
KEY_SAVED = "I saved this key in our password manager"
KEYS_SAVED = "I saved these keys in our password manager"
OUT_OF_DATE = "Not confirmed: this page is out of date."
NOT_TICKED = "Not confirmed."


def pending() -> list[secrets.EscrowKey]:
    """The keys the notice asks about, or ``[]`` when that cannot be known.

    The shell renders the notice on every signed-in page, error pages
    included, so a database that cannot be read means no notice rather
    than a second failure.
    """
    try:
        return secrets.unescrowed()
    except DatabaseError:
        return []


def shown(key: secrets.EscrowKey) -> str:
    """One key as the form carries it: its ID and fingerprint, never the key.

    ``escrow_notice.html`` writes the same ``ID/fingerprint`` form into each
    hidden ``key`` field.
    """
    return f"{key.key_id}/{key.fingerprint}"


def notice_context(keys, **outcome) -> dict:
    """What ``escrow_notice.html`` renders for ``keys`` and an outcome.

    ``outcome`` is empty on a page load; after an action it holds
    ``confirmed`` (how many keys were recorded), ``stale`` (out of date) or
    ``errors`` (field to message).
    """
    errors = outcome.get("errors", {})
    return {
        "escrow_keys": keys,
        "escrow_errors": errors,
        "escrow_stale": outcome.get("stale", False),
        "escrow_confirmed": outcome.get("confirmed", False),
        # Set after any action, so the shell draws the region even when no
        # key awaits escrow now (the success and out-of-date states).
        "escrow_outcome": bool(outcome),
    }


def answer(request, keys, *, status=200, status_text=None, **outcome):
    """The notice's region (for the helper) or a whole page, after an action."""
    context = {"title": "Save the master key", **notice_context(keys, **outcome)}
    return inplace.respond(
        request,
        TEMPLATE,
        context,
        regions={REGION: REGION_TEMPLATE},
        status=status,
        status_text=status_text,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def confirm(request):
    """Record escrow for the keys the notice showed, once the box is ticked.

    Sign-in is required (the login middleware) and so is the CSRF token
    (Django's middleware). The check against the keys awaiting escrow now
    and the record share one transaction, which takes SQLite's write lock,
    so a key confirmed or added meanwhile cannot slip between them. A GET
    (sign-in returning here after the session ended) goes to the
    Dashboard, which shows the notice again if it still applies.
    """
    if request.method in {"GET", "HEAD"}:
        return HttpResponseRedirect(reverse("sync:dashboard"), status=303)
    posted = sorted(request.POST.getlist("key"))
    ticked = request.POST.get("key_saved") == "yes"
    entry = getattr(request.user, "allowlist_entry", None)
    actor = entry.address if entry is not None else request.user.get_username()
    with transaction.atomic():
        keys = secrets.unescrowed()
        stale = not posted or posted != sorted(shown(key) for key in keys)
        if not stale and ticked:
            secrets.confirm_escrow(keys, actor=actor)
    if stale:
        return answer(request, keys, status=409, status_text=OUT_OF_DATE, stale=True)
    if not ticked:
        label = KEYS_SAVED if len(keys) > 1 else KEY_SAVED
        # The status line adds Confirm's own reason after these words
        # ("Tick … to confirm."), so they do not repeat it.
        return answer(
            request,
            keys,
            status=400,
            status_text=NOT_TICKED,
            errors={"key_saved": f"Tick “{label}” to confirm."},
        )
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(previous_page(request), status=303)
    return answer(request, [], status_text="Confirmed.", confirmed=len(keys))
