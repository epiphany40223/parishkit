"""The Settings pages: one page, one address and one Save per section.

The sections are declared in ``core/settings_sections``; this module
serves them, whatever they hold. ``/settings/`` goes to the first one, and
a row of section links reaches each (Sync UI spec, "Settings").

A section is a region of its page (Sync UI spec, "The in-place helper")
that saves in place (UI-R-010): its form posts to the page's own address
with ``data-inplace``, and the answer is the section's own HTML, which the
helper swaps in, with the outcome for the control's status line. A browser
posting without the helper (UI-R-001 makes that a test, not a person) gets
the whole page, or a redirect back to it once saved.

* **Refused** (400): the section comes back with each field marked and an
  error summary (UI-R-015), showing what was submitted, never a secret
  (UI-R-017).
* **Out of date** (409, UI-R-004): every form carries its section's
  ``version`` (a digest of what the section showed). A save based on a
  version that is no longer current is refused, not merged: a section with
  a Save keeps the person's edits and waits for a reload; the
  administrator list shows the current list, with the typed address kept.
* **During an update**: Settings saves are configuration, so the
  maintenance barrier refuses them (503) like any change; the page's
  controls are unavailable with that reason meanwhile (``sync.js``).

The wizard and these pages share the change functions (``accounts.changes``
and ``core.changes``), so validation and audit cannot drift apart; changes
are audited with the signed-in administrator as the actor.
"""

import functools

from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.views.decorators.http import require_http_methods, require_safe

from parishkit.sync import inplace
from parishkit.sync.accounts import changes

from .settings_sections import SECTIONS, Section, administrators, me, parishsoft

REFUSED = "Not saved: fix the problem above, then save again."
# A refusal about no one field (the last administrator, a gone address).
NOTHING_DONE = "Nothing was changed."
OUT_OF_DATE = "Not saved: this page is out of date."


def form_state(section: Section, outcome: dict) -> dict:
    """The section's form: its version, values, marks and summary.

    ``outcome`` is empty unless the section was just acted on: its
    ``errors`` (field to message), the ``posted`` values to show instead of
    the saved ones, and whether it was ``stale`` (out of date). A row
    action's ``draft`` is the address typed in Add but not added yet, which
    the swapped-in section shows again.

    A refused form keeps the version it was ``checked`` against (UI-R-004):
    it still shows the person's edits, so if someone else saved after the
    check, correcting the error must be refused as out of date rather than
    overwrite that save under a newer version.
    """
    errors = outcome.get("errors", {})
    ids = section.field_ids
    return {
        "version": outcome.get("checked") or section.version(),
        "errors": errors,
        "summary": [
            {"href": f"#{ids[key]}", "id": ids[key], "text": text}
            for key, text in errors.items()
            if key in ids
        ],
        # A refusal that is not about one field (the last administrator,
        # an address someone else removed meanwhile).
        "general": [text for key, text in errors.items() if key not in ids],
        "posted": outcome.get("posted"),
        "stale": outcome.get("stale", False),
        "signed_out": outcome.get("signed_out", False),
        "draft": outcome.get("draft", ""),
        # What a check found, to be confirmed (ParishSoft); None without one.
        "found": outcome.get("found"),
    }


def context(request, section: Section, outcome: dict) -> dict:
    """The context of ``section``'s page, after ``outcome`` if any.

    The sidebar's Settings entry opens the first section: it is the current
    page there, and only the current location on the others, so no page
    marks two links to different addresses as the current page.
    """
    form = form_state(section, outcome)
    return {
        "title": "Settings",
        "current": "settings",
        "current_as": "page" if section is SECTIONS[0] else "true",
        "sections": SECTIONS,
        "section": section,
        "form": form,
        **section.context(request, form),
    }


def act(request, section: Section, change, *, keeps_draft=False):
    """Run one of the section's changes and answer with the section.

    ``change(who)`` makes the change and returns its refusal (field to
    message; empty when saved) and the status words for a saved change. The
    version check and the change share one transaction (SQLite's write
    lock), so nothing can land between them.

    ``keeps_draft``: the action (Remove, Unlink account) swaps the whole
    administrators section, Add's field included, so its form sends the
    address typed there (``settings.js`` copies it) and the answer shows it
    again, whatever the outcome; nothing typed is lost (UI-R-010).
    """
    posted = {key: request.POST.get(key, "") for key in section.shown}
    submitted = request.POST.get("version", "")
    with transaction.atomic():
        # Who may act is re-read under the write lock too: this request was
        # let in before it waited for the lock, and a Remove or Unlink that
        # landed meanwhile ended its session without changing this
        # section's version. Then nothing is changed.
        mine = me(request)
        if mine is None or not mine.bound:
            return refuse_signed_out(request, section)
        stale = submitted != section.version()
        errors, text = ({}, "") if stale else change(mine.address)
    if stale or errors:
        # An out-of-date administrator list shows the current list, with
        # the typed address kept, so a retry needs no reload; the other
        # sections keep the person's edits and wait for one.
        return answer(
            request,
            section,
            status=409 if stale else 400,
            status_text=refusal_words(section, stale, errors),
            errors=errors,
            posted=posted,
            stale=stale,
            # Verified current inside the transaction; the answer renders
            # after it, when another save may already have landed.
            checked=None if stale else submitted,
        )
    signed_out = me(request) is None
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(section.url, status=303)
    if signed_out:
        text += " You are signed out now: sign in again to go on."
    draft = request.POST.get("address", "") if keeps_draft else ""
    return answer(
        request, section, status_text=text, signed_out=signed_out, draft=draft
    )


def refuse_signed_out(request, section: Section):
    """Refuse an action whose administrator was removed or unlinked: the
    helper's 401 ``signed_out`` (its "Your session ended" warning, edits
    kept), or sign-in for a browser posting the form itself."""
    if inplace.is_script_request(request):
        return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
    return redirect_to_login(section.url)


def refusal_words(section: Section, stale: bool, errors: dict) -> str:
    """The status line's words for a refused action."""
    if stale:
        return OUT_OF_DATE
    return REFUSED if set(errors) & set(section.field_ids) else NOTHING_DONE


def answer(request, section: Section, *, status=200, status_text=None, **outcome):
    """The section's region (for the helper) or its whole page."""
    return inplace.respond(
        request,
        section.page,
        context(request, section, outcome),
        regions={section.region: section.template} if section.region else {},
        status=status,
        status_text=status_text,
    )


@require_safe
def first_section(request):
    """``/settings/`` itself: there is no overview, so go to the first
    section."""
    return HttpResponseRedirect(SECTIONS[0].url)


@require_http_methods(["GET", "HEAD", "POST"])
def section_page(request, section: Section):
    """Show a section's page, or save it: the page's Save posts to the
    page's own address."""
    if request.method != "POST":
        return answer(request, section)
    if section.save is None:
        return HttpResponseNotAllowed(["GET", "HEAD"])
    return act(request, section, lambda who: section.save(request.POST, who))


def moved(request, section: Section):
    """An address a section's save had before it had a page (#2517).

    Sign-in may still return to it, so a GET goes to the page. A page left
    open across the update still saves to it, and the helper follows no
    redirect, so a POST is served here.
    """
    if request.method in {"GET", "HEAD"}:
        return HttpResponseRedirect(section.url)
    return section_page(request, section)


def administrators_action(view):
    """Accept a POST of an administrators' action; send a GET to the page.

    An action's address can be reached by GET when sign-in returns to it
    after the session ended mid-edit, or when an error page is reloaded.
    """

    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method in {"GET", "HEAD"}:
            return HttpResponseRedirect(administrators.SECTION.url, status=303)
        return view(request, *args, **kwargs)

    return require_http_methods(["GET", "HEAD", "POST"])(wrapper)


@require_http_methods(["GET", "HEAD", "POST"])
def check_parishsoft(request):
    """Ask ParishSoft which organizations the key opens. It saves nothing, so
    no write lock is held while ParishSoft is waited for. A GET (sign-in
    returning here) goes to the page."""
    section = parishsoft.SECTION
    if request.method != "POST":
        return HttpResponseRedirect(section.url, status=303)
    mine = me(request)
    if mine is None or not mine.bound:
        return refuse_signed_out(request, section)
    try:
        words, found = parishsoft.check(request.user)
    except parishsoft.NotChecked as error:
        if inplace.is_script_request(request):
            return inplace.refuse(request, 409, "not_checked", str(error))
        return answer(request, section, status=409, errors={"check": str(error)})
    return answer(request, section, status_text=words, found=found)


@administrators_action
def add_administrator(request):
    """Put an address on the administrator list."""
    typed = request.POST.get("address", "")
    return act(
        request,
        administrators.SECTION,
        lambda who: (
            changes.add_entry(typed, actor=who),
            "Added. They can sign in now.",
        ),
    )


@administrators_action
def remove_administrator(request, entry_id):
    """Take an address off the list (never the last one)."""
    return act(
        request,
        administrators.SECTION,
        lambda who: (
            changes.remove_entry(entry_id, actor=who),
            "Removed. That address can no longer sign in.",
        ),
        keeps_draft=True,
    )


@administrators_action
def reset_administrator(request, entry_id):
    """Unlink the account bound to an address (it links at its next sign-in)."""
    return act(
        request,
        administrators.SECTION,
        lambda who: (
            changes.reset_entry(entry_id, actor=who),
            "Unlinked. The next account that signs in with it is linked.",
        ),
        keeps_draft=True,
    )
