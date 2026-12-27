"""Changing the update settings on the Updates page (*Proposed, #3214*; the
admin-portal spec, "Updates"): the page's form, its review and its Apply.

Apply writes the server's file at once (``update_settings.save``): there is no
configuration request to follow, so it answers with the page itself, which the
review dialog redraws the form from. Whether the server goes by what was saved is
for the page's status to say, once the updater has read it.
"""

import dataclasses

from django.core import signing
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.config import ConfigError
from parishkit.stewardship import update_policy
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    UserFacing,
    UserFacingError,
    UserFacingStale,
    UserFacingUnavailable,
)

from .admin_editing import form_action, load_intent
from .update_settings import save
from .update_settings_form import UpdateSettingsForm, chosen_settings, review

SALT = "stewardship-update-settings-preview-v1"
UNCHANGED = _("These are the saved settings already.")
# Why the page has no form. The first also has the way out.
NOT_READY = _(
    "This server is not ready for changes here. The next update of the site sets "
    "it up. Until then your IT person can change the settings on the server: see "
    "“The update policy” in the deployment guide."
)
FOLDER = _(
    "The settings can’t be changed here until the folder they are in is put right. "
    "The steps are in the deployment guide, under “The update policy”."
)
NEWER = _(
    "A newer version of this site saved these settings, so they can’t be changed "
    "here until this site is updated."
)
# What to say, and what to do, for each reason a save was refused
# (``update_policy.CannotSave``). Nothing was changed.
REFUSALS = {
    update_policy.BUSY: (
        _("Somebody else is saving these settings right now."),
        _("Choose Cancel, wait a few seconds, then choose Save again."),
    ),
    update_policy.NOT_READY: (
        _("The server can’t save settings here at the moment. Nothing was changed."),
        _("Ask your IT person to check the folder with the update settings."),
    ),
    update_policy.FULL: (
        _("The server’s disk is full, so nothing was changed."),
        _("Ask your IT person to make room on the server, then choose Save again."),
    ),
    update_policy.TOO_LARGE: (
        _(
            "The settings file has other lines in it, added by hand, and is too "
            "large to save. Nothing was changed."
        ),
        _("Ask your IT person to take the added lines out of the file."),
    ),
    update_policy.NEWER_FORMAT: (NEWER, _("Nothing was changed.")),
    update_policy.REFUSED: (
        _("The server refused to save the settings. Nothing was changed."),
        _("Try again. If it happens again, ask your IT person to look at System logs."),
    ),
}


class SaveUnderWay(UserFacing, ConfigError):
    """Another save is under way: only waiting clears it, so it is a warning
    (HTTP 503, UI-R-025)."""


def why_no_form(found, updates, ready):
    """Why the settings cannot be changed here, "" where the status says it
    already, or None when they can. ``ready`` is ``update_policy.writable()``."""
    if updates.state == "missing":
        return ""
    if found.state == update_policy.NEWER:
        return NEWER
    if ready:
        return None
    # ``read`` gives this mark for a directory that the updater does not trust.
    untrusted = found.state == found.mark == update_policy.DAMAGED
    return FOLDER if untrusted else NOT_READY


def form_context(found, updates, base, now, ready, form=None):
    """The page's part about changing the settings. ``base`` is what the form
    starts from: the settings that the page would list, or None. ``form`` is a
    refused one, whose fields hold what was typed, so its hours are not converted
    again."""
    without = why_no_form(found, updates, ready)
    if without is not None:
        return {"form": None, "no_form": without}
    window, chosen = None, chosen_settings(found, updates)
    if form is None:
        form, window = UpdateSettingsForm.drawn_from(found, base, now)
    return {
        "form": form,
        "window": window and dict(zip(("opens", "closes"), window, strict=True)),
        "chosen_zone": chosen and chosen.time_zone,
        "page_url": reverse("admin:updates"),
    }


def _changed_since():
    """The refusal of a page whose settings are not the present ones."""
    return UserFacingStale(
        _(
            "The update settings changed since you opened this page: in another "
            "tab, by another Administrator, or on the server. Nothing was changed."
        ),
        fix=_("Reload the page to see them, then make your change again."),
        reason="stale_page",
    )


def _refuse(reason):
    """Raise the refusal of a save for ``reason``."""
    message, fix = REFUSALS[reason]
    kind = SaveUnderWay if reason == update_policy.BUSY else UserFacingUnavailable
    raise kind(message, fix=fix)


def answer(request, service, actor, found, updates, base, ready):
    """The answer to the page's POST, or the refused form for the page to draw.

    Review answers with the review dialog's fragment and Apply with a redirect to
    the page. A refusal that is not about a field is raised, so the dialog shows
    it and the form keeps what was typed.
    """
    action = form_action(
        request.POST, preview_fields=set(UpdateSettingsForm.base_fields)
    )
    if why_no_form(found, updates, ready) is not None:
        newer = found.state == update_policy.NEWER
        _refuse(update_policy.NEWER_FORMAT if newer else update_policy.NOT_READY)
    if action == "confirm":
        return _apply(request, service, actor)
    if request.POST.get("reviewed") != found.mark:
        raise _changed_since()
    chosen = chosen_settings(found, updates)
    form = UpdateSettingsForm(request.POST, chosen=chosen, base=base)
    if not form.is_valid():
        return form
    # Compared as a save would tidy them: a person may have written the file.
    if found.settings and form.settings == update_policy.checked(found.settings):
        raise UserFacingError(UNCHANGED, fix=_("Nothing was changed."))
    intent = {
        "actor": str(actor.identity),
        "reviewed": found.mark,
        "settings": dataclasses.asdict(form.settings),
    }
    said = review(found.settings, form.settings)
    return render(
        request,
        "stewardship/updates-review.html",
        {**said, "preview": signing.dumps(intent, salt=SALT)},
    )


def _apply(request, service, actor):
    """Save what was reviewed; the same Apply again answers the same."""
    here = reverse("admin:updates")
    intent = load_intent(request.POST.get("preview", ""), actor, salt=SALT, link=here)
    try:
        save(
            request,
            service,
            reviewed=intent["reviewed"],
            settings=update_policy.Settings(**intent["settings"]),
        )
    except update_policy.CannotSave as error:
        _refuse(error.reason)
    except StaleRecordError as error:
        raise _changed_since() from error
    return redirect(here)
