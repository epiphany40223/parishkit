"""The setup wizard: reached only with the one-time setup code.

``/setup/`` asks for the setup code (``tokens``; the pages call the token
a code, because the person types it). A correct, unclaimed code is claimed
by that browser, which then walks the steps for the code's scope:

* first-run setup: sign-in provider, first administrator, save the master
  key, time zone (and ParishSoft), then review and finish;
* a code issued by host recovery after setup: sign-in provider, then
  review and finish.

The wizard follows UI-R-040 (Sync UI spec, "First-run setup wizard"): a
step bar and step list say where the person is; the primary button reads
"Continue to <next step>" (``components/wizard.js`` switches it to "Save
and continue" once the step has changes); Back never saves; leaving is an
explicit "Leave setup". Each step saves when its primary is pressed, so a
step can be revisited, but a step opens only once every earlier step has
been completed in this session (the progress is stored in the session
that claimed the code, so leaving and returning resumes). Finishing
invalidates the code, records that setup has finished (which opens
sign-in) and says so.

A refused step marks each field and lists the errors in a summary
(UI-R-015). Secrets are never sent back to the browser (UI-R-017), and the
master key never passes through it: the step names its file, ID and
fingerprint and the host command that prints it. Escrow is mandatory: the
step refuses without a key (naming the host command that creates one) and
without its tickbox, and records each key it showed as escrowed.

Each step form carries the revision of what the step showed as saved; a
save whose step was changed since (in another tab sharing the claim) is
refused as out of date, never merged (UI-R-004).

Saves are configuration, so they are not maintenance-exempt: while an
update installs, the barrier refuses them like any change (core spec,
"Maintenance barrier").

Wrong codes are logged, not audited: anyone can send them, and the audit
trail is append-only.
"""

import logging

from django.contrib.auth.decorators import login_not_required
from django.db import transaction
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.sync import audit, inplace, maintenance, secrets
from parishkit.sync.accounts import changes
from parishkit.sync.accounts.identity import normalize_address
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, KINDS, NAMES
from parishkit.sync.accounts.sessions import session_exempt
from parishkit.sync.accounts.words import address_words, saved_kind
from parishkit.sync.core import changes as core_changes
from parishkit.sync.core.changes import zone_groups, zone_label
from parishkit.sync.core.models import CoreSettings

from . import tokens
from .middleware import setup_exempt
from .models import IDENTITY, SETUP, SetupToken

LOGGER = logging.getLogger(__name__)
ACTOR = "setup wizard"
# The steps completed in the session that claimed the code.
DONE = "sync_setup_done"
# The provider's kind when the first administrator was saved (``steps_done``).
NAMED_FOR = "sync_setup_named_for"
# One-shot: the provider kind, set when this browser has just finished.
FINISHED = "sync_setup_finished"
# The host command that issues a new code, before or after setup.
RECOVER = "sudo parishkit-sync recover setup-token"
# The one that puts a name on the allowlist.
RECOVER_ADD = "sudo parishkit-sync recover add NAME"

STEPS = {
    SETUP: ("provider", "administrator", "escrow", "timezone", "finish"),
    IDENTITY: ("provider", "finish"),
}
# The step names of the Sync UI spec's "First-run setup wizard".
TITLES = {
    "provider": "Sign-in provider",
    "administrator": "First administrator",
    "escrow": "Save the master key",
    "timezone": "Time zone and ParishSoft",
    "finish": "Review and finish",
}
# The element each field's error summary entry links to (UI-R-015).
FIELD_IDS = {
    "kind": "w-kind-google",
    "client_id": "w-client-id",
    "client_secret": "w-secret",
    "tenant_id": "w-tenant",
    "address": "w-admin",
    "key_saved": "w-key-saved",
    "keyring": "w-keyring",
    "provider_secret": "w-provider-secret",
    "timezone": "w-tz",
}
KEY_SAVED = "I saved the key in our password manager"
KEYS_SAVED = "I saved the keys in our password manager"


def step_url(name: str) -> str:
    """The address of one wizard step."""
    return reverse("sync:setup-step", args=[name])


def first_open(steps, done) -> str:
    """The first step not yet done (the last step when all are)."""
    return next((name for name in steps if name not in done), steps[-1])


def steps_done(request) -> list:
    """The steps done in this session. The first administrator's counts only for the
    kind of provider it was saved with: another one compares another name
    (``accounts.words``), so setup asks again, with the same entry in the field."""
    done = request.session.get(DONE, [])
    if request.session.get(NAMED_FOR) == saved_kind():
        return done
    return [name for name in done if name != "administrator"]


def page(request, template: str, context: dict, status: int = 200):
    """Render a setup page (no sidebar: the visitor is not signed in).

    Its ``state_url`` is the setup pages' own passive read, so the shared
    maintenance watch in ``sync.js`` lifts the barrier in place (UI-R-012,
    UI-R-013) without a session to ask about.
    """
    return render(
        request,
        template,
        {"setup": True, "state_url": reverse("sync:setup-state"), **context},
        status=status,
    )


@login_not_required
@setup_exempt
@session_exempt
@never_cache
@require_safe
def state(request):
    """The setup pages' passive state read: is an update installing, and
    has setup finished.

    Answered to anyone, with or without a claim, because it says nothing a
    setup page does not already show. ``session_exempt``: no middleware
    evaluates the session for it, so it never renews an administrator's
    session, ends an expired one (which would drop a setup claim held in
    it) or creates one (UI-S-003).
    """
    return JsonResponse(
        {
            "maintenance": maintenance.state(),
            "setup_finished": CoreSettings.setup_finished(),
        }
    )


def ended(request, reason: str, status: int = 200):
    """The "This setup code no longer works" page, with what to do.

    ``reason`` is ``used`` (claimed in another browser), ``replaced`` (a
    newer code replaced it) or ``finished`` (setup finished, which ended
    it). The Sync UI spec lists it among the whole-page states.
    """
    provider = IdentityProvider.current()
    return page(
        request,
        "sync/setup_ended.html",
        {
            "title": "This setup code no longer works",
            "reason": reason,
            "recover": RECOVER,
            "provider_name": NAMES.get(provider.kind) if provider else None,
        },
        status,
    )


@login_not_required
@setup_exempt
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def enter(request):
    """Ask for the setup code; a correct one opens the wizard.

    A browser that holds a claim goes on where it left off. One whose claim
    no longer stands (host recovery replaced the code) is told the code no
    longer works, once; one that has just finished is told so, once.
    """
    token = tokens.claimed(request)
    if token is not None:
        steps = STEPS[token.scope]
        return HttpResponseRedirect(step_url(first_open(steps, steps_done(request))))
    if request.method != "POST":
        if tokens.CLAIM in request.session:
            # The claim this browser held is gone: drop it, so a reload
            # shows the code form, and say why it stopped working.
            request.session.pop(tokens.CLAIM)
            request.session.pop(DONE, None)
            reason = "replaced" if SetupToken.objects.exists() else "finished"
            return ended(request, reason)
        kind = request.session.pop(FINISHED, None)
        if kind is not None:
            return page(
                request,
                "sync/setup_finished.html",
                {"title": "Setup is finished", "provider_name": NAMES.get(kind)},
            )
    context = {
        "title": "Set up ParishKit Sync",
        "finished": CoreSettings.setup_finished(),
        "recover": RECOVER,
    }
    if request.method == "POST":
        candidate = request.POST.get("code", "").strip()
        token = tokens.claim(request, candidate)
        if token is None:
            LOGGER.info("setup code refused")
            if candidate and tokens.used(candidate):
                return ended(request, "used", 403)
            message = (
                "Enter the setup code that was shown on the server."
                if not candidate
                else "This setup code doesn't work. Check that you copied all of it."
            )
            return page(
                request,
                "sync/setup_enter.html",
                {
                    **context,
                    "errors": {"code": message},
                    "summary": [{"href": "#w-code", "text": message}],
                },
                403,
            )
        request.session[DONE] = []
        audit.record("setup.token_claimed", actor=ACTOR, details={"scope": token.scope})
        return HttpResponseRedirect(step_url(STEPS[token.scope][0]))
    return page(request, "sync/setup_enter.html", context)


@login_not_required
@setup_exempt
@never_cache
@require_safe
def left(request):
    """Where "Leave setup" lands: saved steps are kept; how to carry on."""
    token = tokens.claimed(request)
    resume = None
    if token is not None:
        resume = TITLES[first_open(STEPS[token.scope], steps_done(request))]
    return page(
        request,
        "sync/setup_left.html",
        {
            "title": "You left setup",
            "resume": resume,
            "finished": CoreSettings.setup_finished(),
        },
    )


@login_not_required
@setup_exempt
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def step(request, name):
    """Show one step, or save it and go on when its primary is pressed."""
    token = tokens.claimed(request)
    if token is None:
        return HttpResponseRedirect(reverse("sync:setup"))
    steps = STEPS[token.scope]
    if name not in steps:
        raise Http404
    done = steps_done(request)
    index = steps.index(name)
    for earlier in steps[:index]:
        if earlier not in done:
            return HttpResponseRedirect(step_url(earlier))

    errors = {}
    stale = False
    if request.method == "POST":
        # Re-check the claim and the step's revision, and save, in one
        # transaction. Sync's SQLite transactions take the write lock when
        # they begin, so host recovery cannot replace the code, Finish
        # cannot close setup, and another tab cannot save this step,
        # between these checks and the step's changes.
        with transaction.atomic():
            if tokens.claimed(request) is None:
                return HttpResponseRedirect(reverse("sync:setup"))
            # UI-R-004: the form was built from what was saved when its
            # page loaded; if another tab sharing this claim has saved the
            # step since, this save would silently undo that one.
            stale = request.POST.get("revision", "") != revision(name, steps)
            if not stale:
                errors = SAVE[name](request, token)
        if stale:
            LOGGER.info("setup step %s refused: changed since its page loaded", name)
        elif name == "finish" and not errors.keys() & {"keyring", "provider_secret"}:
            if errors:
                # Host recovery issued a newer code after this page opened.
                return ended(request, "replaced", 409)
            provider = IdentityProvider.current()
            request.session[FINISHED] = provider.kind if provider else GOOGLE
            return HttpResponseRedirect(reverse("sync:setup"))
        elif not errors:
            if name == "administrator":
                request.session[NAMED_FOR] = saved_kind()
            request.session[DONE] = [*done, name] if name not in done else done
            done = steps_done(request)
            return HttpResponseRedirect(step_url(following_step(steps, done, name)))
    following = following_step(steps, done, name) if name != steps[-1] else None
    rows = progress(steps, done, name)
    done_count = sum(1 for row in rows if row["state"] == "done")
    context = {
        "title": TITLES[name],
        "step": name,
        "scope": token.scope,
        "number": index + 1,
        "count": len(steps),
        "done_count": done_count,
        "next_title": TITLES[following] if following else None,
        "primary": f"Continue to {TITLES[following]}" if following else "Finish setup",
        "back": step_url(steps[index - 1]) if index else None,
        "steps": rows,
        "errors": errors,
        # Out of date (UI-R-004): the step is shown as saved now, with the
        # person's submission kept in its fields to save again; the new
        # revision lets that second save through deliberately.
        "stale": stale,
        "revision": revision(name, steps),
        "url": step_url(name),
        "summary": [
            {"href": f"#{FIELD_IDS[field]}", "text": message}
            for field, message in errors.items()
            if field in FIELD_IDS
        ],
        "google": GOOGLE,
        "entra": ENTRA,
        # A refused step shows what was submitted, not what is saved, so
        # nothing typed is lost and each mark sits on the field it names
        # (UI-R-015); a secret is still never sent back (UI-R-017).
        **CONTEXT[name](
            request, steps, done, request.POST if errors or stale else None
        ),
    }
    status = 409 if stale else 400 if errors else 200
    return page(request, "sync/setup_step.html", context, status)


def revision(name: str, steps) -> str:
    """A short fingerprint of what step ``name`` shows as saved.

    The step form carries it, and a save is refused as out of date when it
    no longer matches (UI-R-004). Review and finish covers every earlier
    step of the scope, since it confirms them all. Built from saved values
    and their change times only, never a secret, so it is safe to render.
    """
    if name == "finish":
        values = [SAVED[other]() for other in steps if other != "finish"]
    else:
        values = SAVED[name]()
    return inplace.fingerprint(values)


# Why setup cannot go on without a key: it names the host command that
# makes the first one (``secrets.CREATE_KEY_COMMAND``).
NO_KEY = str(secrets.NoMasterKey())


def escrow_state() -> tuple[list, str | None]:
    """The keys to escrow and, if there are none to save, why (never a key).

    An unusable keyring (a key file others can read, one Sync cannot open)
    is shown on the escrow step instead of failing the page. So is a
    keyring with no key at all: escrow is mandatory, so setup waits until
    the installer's ``create-key`` has run (``NO_KEY``).
    """
    try:
        keys = secrets.escrow_keys()
    except secrets.KeyringError as exc:
        return [], str(exc)
    if not keys and secrets.any_stored():
        # Stored credentials but no key: the keyring is missing, not new.
        return [], (
            "Sync has stored credentials but finds no master key in its "
            "keyring. Restore the key files from the password manager into "
            "the keyring; a new key cannot read what is already stored."
        )
    if not keys:
        return [], NO_KEY
    return keys, None


def saved_keys() -> list:
    """The master keys the escrow step confirms were saved."""
    keys, problem = escrow_state()
    return [[key.key_id, key.fingerprint] for key in keys] + (
        [["unusable", problem]] if problem else []
    )


def saved_administrator() -> list:
    """The list, and the kind of provider whose names it must have: a page that asked
    for the other kind's (in another tab, or kept for Back) is out of date."""
    return [saved_kind(), changes.saved_allowlist()]


SAVED = {
    # Settings builds its sections' versions from the same functions.
    "provider": changes.saved_provider,
    "administrator": saved_administrator,
    "escrow": saved_keys,
    "timezone": core_changes.saved_timezone,
}


def tip_side(number: int, count: int) -> str:
    """Where step ``number`` of ``count``'s step bar tooltip is anchored.

    ``start`` (at the segment's left edge) for the first half, ``end`` (at
    its right edge) for the last half, and empty (centred) for an odd
    count's middle step, so no tip runs off the screen whatever the count.
    """
    if 2 * number <= count:
        return "start"
    if 2 * number > count + 1:
        return "end"
    return ""


def following_step(steps, done, name) -> str:
    """The step the primary opens from ``name``: the first later step not
    done yet, else the last (Review and finish). So a step revisited from
    the review goes straight back to it, and the label says so."""
    later = steps[steps.index(name) + 1 :]
    return next((step for step in later if step not in done), steps[-1])


def progress(steps, done, current) -> list[dict]:
    """Each step's number, name, address, state and state words.

    States: ``done``; ``current``; ``open`` (not done, but every step
    before it is); ``locked`` (an earlier step is not done yet, so it is
    unavailable with that reason, UI-R-013 and UI-R-040).

    ``tip`` anchors the step's tooltip in the step bar (``tip_side``).
    """
    blocker = next((n for n, name in enumerate(steps, 1) if name not in done), None)
    rows = []
    for number, name in enumerate(steps, 1):
        if name == current:
            state, words = "current", "Current step"
        elif name in done:
            state, words = "done", "Done"
        elif blocker is None or number <= blocker:
            state, words = "open", "Not started"
        else:
            state, words = "locked", f"Opens after step {blocker}"
        rows.append(
            {
                "number": number,
                "name": name,
                "title": TITLES[name],
                "url": step_url(name),
                "state": state,
                "words": words,
                "tip": tip_side(number, len(steps)),
            }
        )
    return rows


# --- each step: what it shows, and how its primary saves it -----------------


def provider_context(request, steps, done, posted) -> dict:
    """The provider's kind, client ID and tenant (``posted`` ones after a
    refusal, else the saved ones), whether a secret is saved (never the
    secret), and each redirect address."""
    provider = IdentityProvider.current()
    redirect_uris = {
        kind: request.build_absolute_uri(
            reverse("openid_connect_callback", args=[kind])
        )
        for kind in KINDS
    }
    kind = provider.kind if provider else GOOGLE
    client_id = provider.client_id if provider else ""
    tenant_id = provider.tenant_id if provider else ""
    if posted is not None:
        kind = posted.get("kind") if posted.get("kind") in KINDS else kind
        client_id = posted.get("client_id", "").strip()
        tenant_id = posted.get("tenant_id", "").strip()
    return {
        "provider": provider,
        "kind": kind,
        "client_id": client_id,
        "tenant_id": tenant_id,
        "secret_set": secrets.readable(IdentityProvider.CLIENT_SECRET),
        "redirect_uris": redirect_uris,
        "redirect_uri": redirect_uris[kind],
    }


def save_provider(request, token) -> dict:
    """Save the provider (``accounts.changes.set_provider``, which Settings
    shares); the secret is kept when the field is left empty."""
    return changes.set_provider(request.POST, actor=ACTOR)


def wizard_entry() -> AllowlistEntry | None:
    """The first administrator this wizard set, if any.

    It is the unbound entry the wizard added (``added_by`` is the wizard).
    Entries added any other way (host recovery's ``recover add``, later
    Settings) or already bound to an account are never this one, so the
    step never replaces them.
    """
    return (
        AllowlistEntry.objects.filter(added_by=ACTOR, issuer="", subject="")
        .order_by("pk")
        .first()
    )


def administrator_context(request, steps, done, posted) -> dict:
    """The addresses already on the allowlist, and the address to show:
    the one submitted after a refusal, else the first administrator the
    wizard set (or the first entry)."""
    entries = list(AllowlistEntry.objects.order_by("pk"))
    mine = wizard_entry() or (entries[0] if entries else None)
    return {
        "entries": entries,
        "address": posted.get("address", "").strip()
        if posted is not None
        else (mine.address if mine else ""),
        "words": address_words(),
    }


def save_administrator(request, token) -> dict:
    """Set the first administrator (optional once anyone is allowlisted).

    The step sets one address: a changed address replaces the entry the
    wizard added before (``wizard_entry``), so a mistyped address does not
    stay allowlisted. Entries added any other way are kept.
    """
    typed = request.POST.get("address", "").strip()
    if not typed and AllowlistEntry.objects.exists():
        return {}
    address = normalize_address(typed)
    if address is None:
        return {"address": address_words().setup_invalid}
    mine = wizard_entry()
    if mine is not None and mine.address == address:
        return {}
    # Settings' Add and Remove (``accounts.changes``), composed: the new
    # address goes on first, so removing the old one never leaves the
    # list empty. An address already on the list stays as it is.
    if not AllowlistEntry.objects.filter(address=address).exists():
        changes.add_entry(address, actor=ACTOR)
    if mine is not None:
        changes.remove_entry(mine.pk, actor=ACTOR)
    return {}


def escrow_context(request, steps, done, posted) -> dict:
    """Facts about each master key to save (never the key) and the tickbox.

    With no key yet, or an unusable keyring, it names the problem (for no
    key, the host command that creates one) and setup waits until it is
    fixed.
    """
    keys, problem = escrow_state()
    if posted is not None:
        # A refused save shows what was submitted, except a tick refused as
        # out of date: it was given for other keys than the ones shown now.
        ticked = posted.get("key_saved") == "yes" and posted.get(
            "revision"
        ) == revision("escrow", steps)
    else:
        # Ticked on a revisit only while every key shown is confirmed, so a
        # key added since then needs a tick of its own.
        ticked = bool(keys) and not secrets.unescrowed()
    return {
        "keys": keys,
        "keyring_problem": problem,
        "no_key": problem == NO_KEY,
        "key_saved_label": KEYS_SAVED if len(keys) > 1 else KEY_SAVED,
        "key_saved": ticked,
    }


def save_escrow(request, token) -> dict:
    """Require the tickbox, then record every key shown as escrowed.

    Refused with no key (naming the host command that creates one) and
    with an unusable keyring: a key nobody can read is no backup. The keys
    are the ones the page showed: the step's revision covers their IDs and
    fingerprints, so a key added since makes the save out of date first.
    ``confirm_escrow`` writes the one audit record, with IDs and
    fingerprints only; once recorded, no page shows the escrow notice for
    these keys.
    """
    keys, problem = escrow_state()
    if problem:
        return {"keyring": problem}
    if request.POST.get("key_saved") != "yes":
        label = KEYS_SAVED if len(keys) > 1 else KEY_SAVED
        return {"key_saved": f"Tick “{label}” to continue."}
    secrets.confirm_escrow(keys, actor=ACTOR)
    return {}


def timezone_context(request, steps, done, posted) -> dict:
    """The zone to show and the zones to choose from.

    The zone shown is the submitted one after a refusal, else the saved
    one. Only while no zone was ever saved (``CoreSettings.timezone`` is
    empty; not this code's progress, since a new code keeps every saved
    value) is the select marked for ``wizard.js`` to start it as the
    browser's own zone.
    """
    saved = CoreSettings.load().timezone
    return {
        "timezone": posted.get("timezone", "")
        if posted is not None
        else saved or "UTC",
        "zone_groups": zone_groups(),
        "timezone_unset": not saved and posted is None,
    }


def save_timezone(request, token) -> dict:
    """Save the parish time zone, one of the select's zones
    (``core.changes.set_timezone``, which Settings shares)."""
    return core_changes.set_timezone(request.POST.get("timezone", ""), actor=ACTOR)


def finish_context(request, steps, done, posted) -> dict:
    """What each step saved, for Review and finish (never a secret)."""
    provider = IdentityProvider.current()
    timezone = CoreSettings.load().zone
    # Only setup has the escrow step; recovering sign-in does not.
    keys, problem = escrow_state() if "escrow" in steps else ([], None)
    return {
        "no_key": problem == NO_KEY,
        "provider": provider,
        "provider_name": NAMES.get(provider.kind) if provider else None,
        "secret_set": secrets.readable(IdentityProvider.CLIENT_SECRET),
        "entries": AllowlistEntry.objects.order_by("pk"),
        "words": address_words(),
        "recover_add": RECOVER_ADD,
        "keys": keys,
        "keyring_problem": problem,
        "timezone_label": zone_label(timezone),
        "change": {name: step_url(name) for name in steps},
    }


def save_finish(request, token) -> dict:
    """Finish: invalidate the code and open sign-in.

    Not while the keyring is unusable: a key nobody can read is no backup,
    and sign-in could not read its client secret either.
    """
    scope = token.scope
    if scope == SETUP and (problem := escrow_state()[1]):
        return {"keyring": problem}
    if not secrets.readable(IdentityProvider.CLIENT_SECRET):
        # Sign-in would open closed: the saved secret's key is gone or
        # changed since the provider step.
        return {
            "provider_secret": "Sync cannot read the saved client secret. "
            "Change the sign-in provider and enter the secret again."
        }
    request.session.pop(DONE, None)
    with transaction.atomic():
        if not tokens.finish(request, token):
            # Host recovery replaced the code after this page was opened.
            return {"finish": "This setup code was replaced by a newer one."}
        if scope == SETUP:
            CoreSettings.load().finish_setup()
        audit.record("setup.finished", actor=ACTOR, details={"scope": scope})
    return {}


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
