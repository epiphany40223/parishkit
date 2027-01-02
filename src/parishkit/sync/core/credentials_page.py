"""The Credentials page: slots, stored credentials and encryption keys (#2213).

Sync UI spec, "Credentials"; credential-store spec. The page shows facts
about each credential, never a value (UI-R-017): its fingerprint, kind
facts, who set it and when, when a job last used it and which master key
encrypts it. Three parts:

* **Slots** (region ``slots-region``): every slot the core and the
  installed modules declare, with its credential and status. Its row
  action opens a dialog that binds the slot in place (UI-R-010): the form
  posts to ``bind``, and the answer is the region's HTML. The answer also
  carries the Stored credentials table (``data-inplace-also`` in
  ``sync.js``), whose "Slots …" lines a binding changes.

  * **Refused** (400): the credential cannot fill the slot (deleted, or of
    another kind) or the slot no longer exists; nothing changes.
  * **Out of date** (409, UI-R-004): the form carries the version of every
    binding the page showed; if any changed since, nothing is saved. The
    region shows the bindings as they are now under the current version,
    and the slot's dialog comes back open with the person's choice still
    selected and a notice saying what the slot holds now, so Save applies
    the choice without a reload (as Settings' administrator list keeps
    the typed address). A choice that can no longer fill the slot is not
    kept: the notice says so. Cancel discards a kept choice: reopened from
    the row, the dialog shows the current binding.
  * **During an update**: binding is configuration, so the maintenance
    barrier refuses it (503) like any change.

* **Stored credentials** (region ``stored-region``): every stored record,
  each module credential linking to its own page
  (``credential_actions``), with Reconnect (a kind with a connect flow),
  Replace and Delete. Delete asks first in a dialog that names the slots
  it would empty, and saves in place; it is unavailable, with the reason,
  while an owner that is on uses the credential. Secrets with no module
  kind, such as the sign-in client secret, are listed but never offered
  actions here: Settings changes that one.
* **Encryption keys** (region ``keys-region``): the keys in use with their
  counts, retired keys, records that cannot be read, and re-encryption's
  progress, all read from the database and the keyring
  (``reencrypt.progress``) because gunicorn's workers share no memory.
  Self-updating regions (UI-R-012) arrive with #2460; until then a Refresh
  control reads the region again in place.
"""

import re
from datetime import UTC, datetime
from math import ceil

from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.sync import inplace, secrets
from parishkit.sync.accounts.models import IdentityProvider
from parishkit.sync.secrets import credentials, reencrypt, slots
from parishkit.sync.secrets.kinds import KINDS

from .settings_sections.base import me

TEMPLATE = "sync/credentials.html"
REGIONS = {
    "slots-region": "sync/credentials_slots.html",
    "stored-region": "sync/credentials_stored.html",
    "keys-region": "sync/credentials_keys.html",
}
OUT_OF_DATE = "Not saved: this page is out of date."
REFUSED = "Not saved: nothing was changed."

# Each slot state's word class, icon and word (UI-R-022: a word, a shape
# and a colour); "expiring" counts its days instead.
STATES = {
    slots.NOT_SET: ("badge-neutral", "unset", "Not set"),
    slots.VALID: ("badge-success", "ok", "Valid"),
    slots.EXPIRING_SOON: ("badge-warning", "expires", "Expiring"),
    slots.REFRESH_FAILED: ("badge-danger", "refresh-failed", "Refresh failed"),
    slots.UNREADABLE: ("badge-danger", "error", "Unreadable"),
    slots.NOT_AUTHORIZED: ("badge-warning", "link-broken", "Not authorized"),
}


def bindings_version(bound: dict | None = None) -> str:
    """The Slots region's version: every binding (owner, slot, credential)."""
    bound = slots.bindings() if bound is None else bound
    return inplace.fingerprint(sorted([*key, name] for key, name in bound.items()))


def article(words: str) -> str:
    """``words`` with "a" or "an" before it (kind labels such as "API key")."""
    return f"{'an' if words[:1].lower() in 'aeiou' else 'a'} {words}"


def kinds_text(kinds: tuple[str, ...]) -> str:
    """A slot's kinds in words: "an API key" or "a Slack token or an API key"."""
    return " or ".join(article(KINDS[kind].label) for kind in kinds)


def status_badge(status: slots.SlotStatus) -> dict:
    """A slot status's badge: its class, icon and word."""
    css, icon, word = STATES[status.state]
    if status.state == slots.EXPIRING_SOON and status.expires_at:
        left = (status.expires_at - timezone.now()).total_seconds()
        days = max(1, ceil(left / 86400))
        word = f"Expires in {days} day{'s' if days != 1 else ''}"
    return {"css": css, "icon": icon, "word": word}


def status_notes(owned: slots.Owned, status: slots.SlotStatus) -> list[str]:
    """The sub-lines under a slot's status: why it needs attention."""
    notes = []
    if status.stale_kind:
        kind = KINDS.get(status.stale_kind)
        label = kind.label if kind else "credential"
        notes.append(
            f"Bound to {article(label)}, which this slot no longer accepts. "
            "Choose another credential."
        )
    elif status.state == slots.UNREADABLE:
        notes.append("Its master key is missing: restore the key or replace it.")
    if status.state == slots.NOT_SET and owned.slot.required and not owned.on:
        notes.append("Needed before the module is turned on")
    elif status.state == slots.NOT_SET and owned.slot.required:
        notes.append("Needed: what uses it fails until it is set")
    elif status.state == slots.NOT_SET:
        notes.append("Optional")
    elif status.state != slots.UNREADABLE and not status.checked:
        notes.append("Not checked")
    return notes


def escape_id(name: str) -> str:
    """``name`` with every character but an ASCII letter or digit written as
    ``_`` and its UTF-8 bytes in hex (``.`` is ``_2e``, ``_`` is ``_5f``).

    Reversible, so two names never share an escape (slot names may differ
    only in punctuation), and the result is a valid id and CSS selector.
    """
    return re.sub(
        r"[^A-Za-z0-9]",
        lambda match: "".join(f"_{byte:02x}" for byte in match[0].encode()),
        name,
    )


def element_id(owner: str, slot: str) -> str:
    """A stable id fragment for a slot's row, button and dialog.

    The owner and the slot are escaped (``escape_id``), so ``--`` between
    them never occurs inside either: no two slots share a fragment, and a
    button can never open another slot's dialog.
    """
    return f"{escape_id(owner)}--{escape_id(slot)}"


def now_uses(slot: str, credential) -> str:
    """What ``slot`` holds now, in words, for the out-of-date notice."""
    if credential is None:
        return f"The slot {slot} has no credential now."
    return f"The slot {slot} uses “{credential.label}” now."


def slot_rows(request, bound: dict, stored: dict, kept: dict | None) -> list[dict]:
    """The Slots table's rows, with each dialog's choices.

    ``?module=X&slot=Y`` (``slots.binding_url``) marks that slot's row;
    an unknown pair marks none. ``kept`` is an out-of-date binding's form
    (its ``owner``, ``slot`` and ``credential``): that slot's dialog comes
    back open (``data-dialog-show``) with the person's choice still
    selected and a notice saying what the slot holds now (UI-R-004), so
    Save applies the choice under the current version without a reload.

    Each dialog's markup default (``checked``) is the slot's current
    binding, and the kept choice rides in ``data-dialog-checked``, which
    sync.js applies as the live state when it shows the dialog: Cancel
    (``form.reset``) then brings back the current binding, not the
    refused choice. A choice that can no longer fill the slot (deleted
    meanwhile, or of a kind the slot no longer takes) is not kept
    (``kept_choice`` is false): the notice says so and asks for another.
    """
    wanted = (request.GET.get("module"), request.GET.get("slot"))
    rows = []
    for owned in slots.all_slots():
        status = slots.status(owned.owner, owned.name)
        name = bound.get((owned.owner, owned.name))
        credential = stored.get(name) if name and not status.stale_kind else None
        choices = [
            {"name": c.name, "label": c.label, "kind": KINDS[c.kind].label}
            for c in slots.choices(owned.owner, owned.name)
        ]
        names = {c["name"] for c in choices} | {""}
        # The radio checked by default: the bound credential, else "No
        # credential" (also for a stale binding, which reads as not set).
        current = name if name in names else ""
        key = (owned.owner, owned.name)
        reopen = kept is not None and (kept["owner"], kept["slot"]) == key
        kept_choice = reopen and kept["credential"] in names
        rows.append(
            {
                "owned": owned,
                "id": element_id(owned.owner, owned.name),
                "status": status,
                "badge": status_badge(status),
                "notes": status_notes(owned, status),
                "credential": credential,
                "bound": name,
                "choices": choices,
                "current": current,
                # The choice sync.js checks on reopening (data-dialog-checked).
                "kept": kept["credential"] if kept_choice else None,
                "kinds": kinds_text(owned.slot.kinds),
                "marked": wanted == key,
                "reopen": reopen,
                "kept_choice": kept_choice,
                "now_uses": now_uses(owned.name, credential) if reopen else "",
            }
        )
    return rows


def join_words(words: list[str]) -> str:
    """``words`` joined as a sentence lists them: "a", "a and b", "a, b and c"."""
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))


def owner_words(use: slots.Use) -> str:
    """Who uses a slot, in words: "Sync itself (the ParishSoft connection)",
    or a module's title with whether it is on: "Google Groups (on)"."""
    if use.owner == slots.CORE:
        return f"{use.owner_label} (the {use.slot_label})"
    return f"{use.owner_label} ({'on' if use.on else 'off'})"


def in_use_words(busy: list[slots.Use]) -> str:
    """Why Delete is refused (UI-R-013): who uses the credential, and what
    to do first."""
    names = list(dict.fromkeys(owner_words(use) for use in busy))
    verb = "uses" if len(names) == 1 else "use"
    where = "its slot" if len(busy) == 1 else "those slots"
    modules = any(use.owner != slots.CORE for use in busy)
    return (
        f"Can't delete: {join_words(names)} {verb} it. Choose another "
        f"credential for {where} first{', or turn the module off' if modules else ''}."
    )


def delete_version(set_at: datetime, used: list[slots.Use]) -> str:
    """What a Delete dialog showed (UI-R-004): when the credential was last
    set and the slots it fills. A replacement or another binding makes it
    stale (``credentials.delete`` checks it under its write lock)."""
    return inplace.fingerprint([set_at, [[u.owner, u.slot] for u in used]])


def delete_state(
    item: credentials.Stored, used: list[slots.Use], outcome: dict | None
) -> dict:
    """A module credential's Delete: refused (with words) or its dialog.

    ``off`` are the slots of modules that are off, which Delete empties and
    the dialog names. ``outcome`` is a Delete answer's (``credential_actions``):
    when it is about this credential, its dialog comes back open
    (``reopen``) with ``notice`` saying why nothing was deleted.
    """
    busy = [use for use in used if use.on]
    reopen = bool(outcome) and outcome.get("name") == item.name
    return {
        "id": escape_id(item.name),
        "refusal": in_use_words(busy) if busy else "",
        "off": [use for use in used if not use.on],
        "version": delete_version(item.set_at, used),
        "reopen": reopen,
        "notice": outcome.get("notice", "") if reopen else "",
    }


def stored_rows(
    stored: list[credentials.Stored],
    bound: dict,
    used: dict[str, list[slots.Use]],
    outcome: dict | None = None,
) -> list[dict]:
    """The Stored credentials table's rows.

    Each names the slots it fills (every binding, an uninstalled module's
    too: it still holds the credential). A secret with no module kind is
    read-only here: the sign-in client secret points to Settings, any other
    is Sync's own; only module credentials get a page, Reconnect, Replace
    and Delete (``delete_state``; ``outcome`` is a Delete answer's).
    """
    names: dict[str, list[str]] = {}
    for (_owner, slot), name in sorted(bound.items()):
        names.setdefault(name, []).append(slot)
    rows = []
    for item in stored:
        row = {
            "item": item,
            "slots": names.get(item.name, []),
            "sign_in": item.name == IdentityProvider.CLIENT_SECRET,
        }
        if item.kind_label:
            row["delete"] = delete_state(item, used.get(item.name, []), outcome)
            row["connect"] = credentials.connect_url(item.name)
        rows.append(row)
    return rows


def key_added(key_id: str) -> datetime | None:
    """When a key was made on the host, read from its ID (``sync-…Z``)."""
    try:
        return datetime.strptime(key_id, "sync-%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def keys_context(stored: list[credentials.Stored]) -> dict:
    """The Encryption keys region: keys, counts and re-encryption progress.

    ``stored`` (``credentials.listing``) already tried to decrypt every
    record: those it could not (no fingerprint) tell ``progress`` which
    records can never move, without decrypting them a second time.
    """
    damaged = [item.key_id for item in stored if item.fingerprint is None]
    try:
        progress = reencrypt.progress(damaged)
    except secrets.KeyringError as exc:
        return {"keys_problem": str(exc)}
    newest = progress.newest
    in_use = [
        (key_id, progress.counts[key_id])
        for key_id in reversed(progress.keys)
        if progress.counts.get(key_id)
    ]
    return {
        "progress": progress,
        "newest_added": key_added(newest) if newest else None,
        "in_use": in_use,
        "retired": [
            key_id
            for key_id in reversed(progress.keys)
            if key_id != newest and not progress.counts.get(key_id)
        ],
        "cannot_read": progress.cannot_read,
        "create_key": secrets.CREATE_KEY_COMMAND,
    }


def context(request, **outcome) -> dict:
    """The page's context; ``outcome`` is a binding's or a Delete's.

    ``refused`` (words) shows at the top of the Slots region after a
    refused binding. ``stale`` (out of date) carries the refused form
    (``kept``): its slot's dialog comes back open with the choice kept,
    or, when that slot is gone, the notice heads the region instead.
    ``delete`` is a Delete answer's outcome (``credential_actions``): a
    refused credential's dialog comes back open, and ``gone`` or
    ``deleted`` head the Stored credentials region.
    """
    bound = slots.bindings()
    stored = credentials.listing()
    kept = outcome.get("kept")
    deleting = outcome.get("delete")
    rows = slot_rows(request, bound, {item.name: item for item in stored}, kept)
    region = inplace.region(request)
    return {
        "title": "Credentials",
        "current": "credentials",
        "version": bindings_version(bound),
        "slot_rows": rows,
        "reopened": any(row["reopen"] for row in rows),
        "stored_rows": stored_rows(stored, bound, slots.uses(), deleting),
        "deleting": deleting or {},
        "settings_url": reverse("sync:settings-sign-in"),
        # A region answer also carries the table beside it that the action
        # changed, which sync.js swaps in too (data-inplace-also): a
        # binding changes the Stored table's slot lines, a Delete the slots.
        "also_stored": region == "slots-region",
        "also_slots": region == "stored-region",
        "stale": outcome.get("stale", False),
        "refused": outcome.get("refused", ""),
        **keys_context(stored),
    }


@require_safe
def credentials_page(request):
    """Show the page (or, for the helper's Refresh, one region of it)."""
    refreshed = inplace.region(request) in REGIONS
    return inplace.respond(
        request,
        TEMPLATE,
        context(request),
        regions=REGIONS,
        status_text="Updated." if refreshed else None,
    )


def signed_out(request):
    """The helper's 401 ``signed_out``, or sign-in for a browser's own POST."""
    if inplace.is_script_request(request):
        return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
    return redirect_to_login(reverse("sync:credentials"))


def change_binding(owner: str, slot: str, chosen: str, actor: str) -> str | None:
    """Bind ``owner``'s ``slot`` to ``chosen`` (empty: unbind); say what changed.

    Returns the status words, or ``None`` when nothing needed changing.
    Raises ``LookupError`` for a slot that no longer exists and
    ``ValueError`` for a credential that cannot fill it.
    """
    slots.declared(owner, slot)
    if slots.bindings().get((owner, slot), "") == chosen:
        return None
    if not chosen:
        slots.unbind(owner, slot, actor=actor)
        return f"Saved. The slot {slot} has no credential now."
    slots.bind(owner, slot, chosen, actor=actor)
    label = next(c.label for c in slots.choices(owner, slot) if c.name == chosen)
    return f"Saved. The slot {slot} uses “{label}” now."


def answer(request, *, status=200, status_text=None, **outcome):
    """The Slots region (in place) or the whole page, after a binding."""
    return inplace.respond(
        request,
        TEMPLATE,
        context(request, **outcome),
        regions=REGIONS,
        status=status,
        status_text=status_text,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def bind(request):
    """Fill a slot with a stored credential, or empty it, in place.

    The version check and the change share one transaction (SQLite's write
    lock), so no other binding can land between them, and who may act is
    re-read under the lock too (as Settings' ``act`` does). A GET (sign-in
    returning here) goes to the page.
    """
    if request.method in {"GET", "HEAD"}:
        return HttpResponseRedirect(reverse("sync:credentials"), status=303)
    owner = request.POST.get("owner", "")
    slot = request.POST.get("slot", "")
    chosen = request.POST.get("credential", "")
    with transaction.atomic():
        mine = me(request)
        if mine is None or not mine.bound:
            return signed_out(request)
        stale = request.POST.get("version", "") != bindings_version()
        words = refusal = None
        if not stale:
            try:
                words = change_binding(owner, slot, chosen, mine.address)
            except LookupError:
                refusal = "That slot no longer exists: a module was removed."
            except ValueError:
                refusal = (
                    "That credential can't fill this slot: it was deleted or "
                    "is of another kind. Choose again."
                )
    if stale:
        # The current bindings under the current version, with the
        # person's choice kept in its reopened dialog (UI-R-004).
        kept = {"owner": owner, "slot": slot, "credential": chosen}
        return answer(
            request, status=409, status_text=OUT_OF_DATE, stale=True, kept=kept
        )
    if refusal:
        return answer(request, status=400, status_text=REFUSED, refused=refusal)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(reverse("sync:credentials"), status=303)
    return answer(
        request,
        status_text=words or f"Nothing changed: the slot {slot} already uses that.",
    )
